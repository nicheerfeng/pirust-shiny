"""通道层：pi-rust 会话客户端与进程池。

一个 PirustService 对应一个会话（一个 pi-rust 子进程），负责：
    生命周期  start / resume_thread / interrupt / close
    回合      stream_turn_items 把运行器事件归一化成 ("event"|"delta"|"final", 载荷)
    会话属性  set_model / set_thinking / rename_thread / archive_thread
    ／用量     token_usage_snapshot / read_thread_token_usage

RuntimePool 管进程数量与空闲回收：最多 MAX_PROCESSES 个，空闲 IDLE_SECONDS 秒释放。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import (
    active_extensions_runtime,
    binary_problem,
    catalog_options,
    public_catalog,
    recent,
    remember,
    resolve_binary,
    resolve_model,
    resolve_thinking,
    sync_system_prompt_file,
    system_prompt,
)
from .data import (
    Thread,
    checked_file,
    create,
    directory,
    file_for,
    file_for_safe,
    get,
    message_blocks,
    read_thread_messages,
    threads,
    update,
    usage_of,
)
from .kernel import IDLE_SECONDS, MAX_PROCESSES, PiConnection, workspace_path
from .skills import merge_command_catalog, project_skill_dirs

PROVIDER = "pi-rust"


def _int(value: object, default: int = 0) -> int:
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return default


# ── 会话标识 ──────────────────────────────────────────────────────────────────


@dataclass
class ThreadSummary:
    thread_id: str
    title: str
    preview: str = ""
    cwd: str = ""
    source: str = PROVIDER
    updated_at: str = ""
    provider: str = PROVIDER
    source_kind: str = "pi"
    parent_thread_id: str = ""


def provider_sid(provider: str, native_id: str) -> str:
    return f"{provider}:{native_id}"


def native_thread_id(sid: str, provider: str = PROVIDER) -> str:
    prefix = f"{provider}:"
    return sid[len(prefix) :] if sid.startswith(prefix) else sid


@dataclass
class PirustSettings:
    cwd: str
    model: str = ""
    thinking: str = ""
    thread_id: str = ""


def context_window(model_key: str) -> int:
    provider, _, model_id = str(model_key or "").partition("/")
    for item in public_catalog():
        if item["provider"] == provider and item["id"] == model_id:
            return _int(item.get("contextWindow"))
    return 0


# ── 会话客户端 ────────────────────────────────────────────────────────────────


class PirustService:
    # 初始化会话连接状态并记录当前进程加载的提示词。
    def __init__(self, settings: PirustSettings) -> None:
        self.settings = settings
        self.conn: PiConnection | None = None
        self._connect_lock = asyncio.Lock()
        self._prompt_content = ""
        self._extensions_fingerprint = ""
        self.thread: Thread | None = None
        self.catalog: list[dict] = []
        self.levels: list[str] = []
        self.usage: dict[str, Any] = {}
        self.last_used_at = time.monotonic()
        self._turn: asyncio.Future | None = None
        self._events: asyncio.Queue | None = None
        self._assistant_text = ""
        self._cwd: Path | None = None

    # ── 静态能力 ──────────────────────────────────────────────────────────────

    @staticmethod
    def ui_options() -> tuple[dict[str, str], str, str]:
        options = catalog_options()
        default_model = resolve_model("")
        default_thinking = recent()["thinking"] or "medium"
        return options, default_model, default_thinking

    @staticmethod
    def model_supports_images(model_key: str) -> bool:
        provider, _, model_id = str(model_key or "").partition("/")
        return any(
            item["provider"] == provider and item["id"] == model_id and item["vision"]
            for item in public_catalog()
        )

    @staticmethod
    def list_thread_summaries(
        *,
        cwd: str = "",
        limit: int = 200,
        search_term: str = "",
        session_dir: str = "",
    ) -> list[ThreadSummary]:
        keyword = search_term.strip().lower()
        rows: list[ThreadSummary] = []
        for thread in threads():
            if cwd and Path(thread.cwd).resolve() != Path(cwd).resolve():
                continue
            if thread.archived:
                continue
            if (
                keyword
                and keyword not in thread.title.lower()
                and keyword not in thread.id.lower()
            ):
                continue
            rows.append(
                ThreadSummary(
                    thread_id=provider_sid(PROVIDER, thread.id),
                    title=thread.title,
                    preview=thread.title,
                    cwd=thread.cwd,
                    updated_at=str(_int(thread.updated)),
                    parent_thread_id="",
                )
            )
            if len(rows) >= limit:
                break
        return rows

    @staticmethod
    def list_archived(cwd: str = "") -> list[ThreadSummary]:
        rows = []
        for thread in threads():
            if not thread.archived:
                continue
            if cwd and Path(thread.cwd).resolve() != Path(cwd).resolve():
                continue
            rows.append(
                ThreadSummary(
                    thread_id=provider_sid(PROVIDER, thread.id),
                    title=thread.title,
                    preview=thread.title,
                    cwd=thread.cwd,
                    updated_at=str(_int(thread.updated)),
                )
            )
        return rows

    @staticmethod
    def read_thread_token_usage(
        thread_id: str, *, cwd: str = "", session_dir: str = ""
    ) -> dict | None:
        try:
            thread = get(native_thread_id(thread_id))
            path = file_for(thread)
        except (ValueError, OSError):
            return None
        if path is None:
            return None
        usage = usage_of(path)
        if usage is None:
            return None
        usage["context"] = context_window(thread.model)
        return usage

    # ── 生命周期 ──────────────────────────────────────────────────────────────

    @property
    def busy(self) -> bool:
        return self._turn is not None

    def touch(self) -> None:
        self.last_used_at = time.monotonic()

    def idle_seconds(self) -> float:
        return time.monotonic() - self.last_used_at

    def _thread_row(self) -> Thread:
        if self.thread is not None:
            return self.thread
        native = native_thread_id(self.settings.thread_id)
        if native:
            self.thread = get(native)
            return self.thread
        thread = create(
            workspace_path(self.settings.cwd),
            self.settings.model,
            self.settings.thinking,
        )
        self.thread = thread
        self.settings.thread_id = provider_sid(PROVIDER, thread.id)
        return thread

    # 串行启动和重连，避免同一会话开启两个运行器进程。
    async def _connect(self, *, reload_prompt: bool = False) -> PiConnection:
        async with self._connect_lock:
            return await self._connect_locked(reload_prompt)

    # 新启动直接加载，已有连接在系统提示词或扩展配置变更时于下一回合前自动重连。
    async def _connect_locked(self, reload_prompt: bool) -> PiConnection:
        ext_paths, ext_env, ext_fp = active_extensions_runtime()
        if self.conn is not None and not self.conn.reader.done():
            if (
                not reload_prompt
                or self.busy
                or (
                    self._prompt_content == system_prompt()
                    and self._extensions_fingerprint == ext_fp
                )
            ):
                return self.conn
            await self.disconnect()
        problem = binary_problem()
        if problem:
            raise RuntimeError(problem)
        thread = self._thread_row()
        self._cwd = Path(thread.cwd)
        directory_path = directory(thread)
        directory_path.mkdir(parents=True, exist_ok=True)
        path = file_for(thread)
        self._events = asyncio.Queue()
        prompt_content = system_prompt()
        prompt_file = sync_system_prompt_file(prompt_content)
        skill_dirs = project_skill_dirs(str(self._cwd))
        conn = PiConnection.start(
            self._cwd,
            directory_path,
            thread.id,
            path,
            resolve_binary(),
            self._on_event,
            self._on_disconnect,
            system_prompt_file=prompt_file,
            skill_dirs=skill_dirs,
            extensions=ext_paths,
            extra_env=ext_env,
        )
        self._prompt_content = prompt_content
        self._extensions_fingerprint = ext_fp
        self.conn = conn
        state = await conn.request("get_state", timeout=30)
        if state.get("sessionId") != thread.id:
            await conn.close()
            self.conn = None
            raise RuntimeError("Pi Rust 返回了不同的会话标识")
        self.catalog = self._catalog(await conn.request("get_available_models"))
        available = {f"{i['provider']}/{i['id']}" for i in self.catalog}

        # 模型：会话自身 → 最近使用 → 列表第一个
        target = thread.model if thread.model in available else ""
        if not target:
            latest = recent()["model"]
            target = latest if latest in available else ""
        if not target and self.catalog:
            first = self.catalog[0]
            target = f"{first['provider']}/{first['id']}"
        if target:
            provider, _, model_id = target.partition("/")
            await conn.request("set_model", provider=provider, modelId=model_id)
            if thread.model != target:
                self.thread = update(thread.id, model=target)

        # 思考等级：会话自身 → 最近使用 → 第一个可用
        self.levels = await self._levels(conn)
        level = resolve_thinking(thread.thinking, self.levels)
        if level:
            await conn.request("set_thinking_level", level=level)
            if thread.thinking != level:
                self.thread = update(thread.id, thinking=level)

        self._bind_file(state)
        if self.thread is not None:
            remember(self.thread.model, self.thread.thinking)
        return conn

    @staticmethod
    def _catalog(result: dict) -> list[dict]:
        return [
            {
                "provider": item.get("provider"),
                "id": item.get("id"),
                "name": item.get("name") or item.get("id"),
                "vision": "image" in (item.get("input") or []),
                "reasoning": bool(item.get("reasoning")),
                "contextWindow": item.get("contextWindow"),
            }
            for item in result.get("models", [])
            if isinstance(item, dict) and item.get("provider") and item.get("id")
        ]

    @staticmethod
    async def _levels(conn: PiConnection) -> list[str]:
        result = await conn.request("get_available_thinking_levels")
        return [item for item in result.get("levels", []) if isinstance(item, str)]

    def _bind_file(self, state: dict) -> None:
        raw = state.get("sessionFile")
        if not isinstance(raw, str) or self.thread is None:
            return
        path = Path(raw)
        if path.parent != directory(self.thread) or path.suffix != ".jsonl":
            raise ValueError("Pi Rust 返回的存档位置超出会话目录")
        if path.is_file():
            checked_file(self.thread, path)
            if self.thread.file != path.name:
                self.thread = update(self.thread.id, file=path.name)

    def _on_event(self, event: dict) -> None:
        if self._events is not None:
            self._events.put_nowait(event)

    def _on_disconnect(self, reason: str) -> None:
        if self._events is not None:
            self._events.put_nowait({"type": "__disconnected__", "error": reason})

    async def start(self) -> str:
        await self._connect()
        return self.settings.thread_id

    async def resume_thread(self, thread_id: str) -> str:
        native = native_thread_id(thread_id)
        self.settings.thread_id = provider_sid(PROVIDER, native)
        self.thread = get(native)
        if self.conn is not None:
            await self.conn.close()
            self.conn = None
        await self._connect()
        return self.settings.thread_id

    # 复用独立的只读存档入口，不依赖运行器连接。
    async def read_thread_messages(self) -> list[dict]:
        return await asyncio.to_thread(read_thread_messages, self._thread_row())

    async def commands(self) -> list[dict]:
        cwd = str(self._cwd or self.settings.cwd or "")
        runtime_cmds: list[dict] = []
        if self.conn is not None and not self.conn.closed and not self.conn.reader.done():
            with contextlib.suppress(RuntimeError, TimeoutError, ValueError):
                result = await self.conn.request("get_commands", timeout=3)
                runtime_cmds = [
                    entry for entry in result.get("commands", []) if isinstance(entry, dict)
                ]
        return merge_command_catalog(runtime_cmds, cwd)

    async def compact(self, instructions: str = "") -> dict[str, Any]:
        conn = await self._connect()
        fields: dict[str, Any] = {}
        clean = str(instructions or "").strip()
        if clean:
            fields["customInstructions"] = clean
        return await conn.request("compact", timeout=60, **fields)

    async def reload_commands(self) -> list[dict]:
        """技能注销/恢复或 /reload 后刷新运行器已加载技能并返回最新命令目录。"""
        if self.conn is not None and not self.conn.closed and not self.conn.reader.done() and not self.busy:
            with contextlib.suppress(RuntimeError, TimeoutError, ValueError):
                await self.conn.request("prompt", message="/reload", timeout=10)
        return await self.commands()

    # ── 回合 ──────────────────────────────────────────────────────────────────

    # 回合开始前确认运行器加载了最新保存的提示词。
    async def stream_turn_items(
        self, prompt: str, image_paths: list[str] | None = None
    ) -> AsyncIterator[tuple[str, Any]]:
        """把一次回合压成三种载荷：event（过程）、delta（增量文本）、final（最终回答）。"""
        conn = await self._connect(reload_prompt=True)
        if self._events is None:
            raise RuntimeError("事件队列未初始化")
        thread = self._thread_row()
        selected = next(
            (i for i in self.catalog if f"{i['provider']}/{i['id']}" == thread.model),
            None,
        )
        if image_paths and selected is not None and not selected["vision"]:
            raise ValueError("当前模型不支持图片，请切换到支持图片的模型")

        images = await asyncio.to_thread(load_images, image_paths or [])
        self._assistant_text = ""
        self._thinking_text = ""
        self._turn = asyncio.get_running_loop().create_future()
        try:
            prompt_res = await conn.request("prompt", message=prompt, images=images)
            handled_locally = (
                isinstance(prompt_res, dict)
                and prompt_res.get("agentInvoked", True) == False  # noqa: E712
            )
            while True:
                if self._turn.done():
                    break
                try:
                    event = (
                        self._events.get_nowait()
                        if handled_locally
                        else await asyncio.wait_for(self._events.get(), timeout=0.25)
                    )
                except asyncio.QueueEmpty:
                    if handled_locally:
                        if not self._turn.done():
                            self._turn.set_result(prompt_res)
                        break
                    continue
                except TimeoutError:
                    continue
                kind = event.get("type")
                if kind == "__disconnected__":
                    raise RuntimeError(str(event.get("error") or "运行器已断开"))
                if kind == "message_update":
                    delta = event.get("assistantMessageEvent") or {}
                    if isinstance(delta, dict):
                        dtype = delta.get("type")
                        if dtype == "text_delta":
                            chunk = str(delta.get("delta") or "")
                            if chunk:
                                self._assistant_text += chunk
                                yield "delta", chunk
                        elif dtype == "thinking_delta":
                            chunk = str(delta.get("delta") or "")
                            if chunk:
                                self._thinking_text += chunk
                                yield "thinking", chunk
                        elif dtype == "thinking_end":
                            content = str(
                                delta.get("content") or delta.get("thinking") or ""
                            )
                            if content and not self._thinking_text:
                                self._thinking_text = content
                elif kind == "message_end":
                    message = event.get("message") or {}
                    if isinstance(message, dict) and message.get("role") == "assistant":
                        text, thinking, tools = message_blocks(message)
                        thinking_body = (thinking or self._thinking_text).strip()
                        if thinking_body:
                            yield "thinking_done", thinking_body
                        self._thinking_text = ""
                        if tools:
                            narrative = (text or self._assistant_text).strip()
                            if narrative:
                                yield "narrative", narrative
                            self._assistant_text = ""
                        elif text:
                            self._assistant_text = text
                        usage = message.get("usage")
                        if isinstance(usage, dict):
                            self.usage = {
                                k: int(v)
                                for k, v in usage.items()
                                if k in {"input", "output", "totalTokens"}
                                and isinstance(v, (int, float))
                            }
                elif kind in {"tool_execution_start", "tool_execution_end"}:
                    starting = kind == "tool_execution_start"
                    if starting:
                        if self._thinking_text.strip():
                            yield "thinking_done", self._thinking_text.strip()
                            self._thinking_text = ""
                        if self._assistant_text.strip():
                            yield "narrative", self._assistant_text.strip()
                            self._assistant_text = ""
                    name = str(event.get("toolName") or "工具")
                    yield (
                        "tool",
                        {
                            "id": str(event.get("toolCallId") or name),
                            "phase": "start" if starting else "end",
                            "name": name,
                            "line": f"{name} 开始执行"
                            if starting
                            else f"{name} 执行完成",
                            "args": event.get("args") or event.get("arguments"),
                            "result": "" if starting else _tool_output(event),
                            "isError": bool(event.get("isError")),
                        },
                    )
                elif kind == "command_output":
                    output_text = str(event.get("text") or "").strip()
                    if output_text:
                        self._assistant_text = (
                            f"{self._assistant_text}\n\n{output_text}"
                            if self._assistant_text.strip()
                            else output_text
                        )
                elif kind in {"auto_compaction_start", "compaction_start"}:
                    yield "event", {"kind": "progress", "line": "正在压缩上下文"}
                elif kind == "auto_retry_start":
                    yield "event", {"kind": "progress", "line": "正在重试模型请求"}
                elif kind == "run_limit":
                    yield "event", {"kind": "progress", "line": "已达到本轮运行限制"}
                elif kind == "agent_settled" or (
                    kind == "prompt_result" and event.get("agentInvoked", True) == False  # noqa: E712
                ):
                    if self._turn is not None and not self._turn.done():
                        self._turn.set_result(event)
                    break

            if self.conn is not None and not self.conn.reader.done():
                with contextlib.suppress(RuntimeError, TimeoutError, ValueError):
                    state = await asyncio.wait_for(
                        self.conn.request("get_state"), timeout=8
                    )
                    self._bind_file(state)
            if self._assistant_text.strip():
                yield "final", self._assistant_text.strip()
            yield "event", {"kind": "completed", "line": "回合完成"}
        finally:
            self._turn = None
            self.touch()

    # ── 会话属性 ──────────────────────────────────────────────────────────────

    async def set_model(self, model: str) -> None:
        """切换当前会话模型，并记为最近使用。"""
        provider, separator, model_id = str(model or "").partition("/")
        if not separator:
            raise ValueError("模型标识无效")
        conn = await self._connect()
        await conn.request("set_model", provider=provider, modelId=model_id)
        if self.thread is not None:
            self.thread = update(self.thread.id, model=model)
        remember(model, self.thread.thinking if self.thread else "")

    async def set_thinking(self, level: str) -> None:
        """切换当前会话思考等级，并记为最近使用。"""
        conn = await self._connect()
        levels = self.levels or await self._levels(conn)
        if level not in levels:
            raise ValueError("当前模型不支持该思考等级")
        await conn.request("set_thinking_level", level=level)
        if self.thread is not None:
            self.thread = update(self.thread.id, thinking=level)
        remember(self.thread.model if self.thread else "", level)

    # 固定本次要停止的回合，避免等待 RPC 时回合已结束而读到空状态。
    async def interrupt(self) -> str:
        turn = self._turn
        if self.conn is not None and turn is not None and not turn.done():
            with contextlib.suppress(RuntimeError, TimeoutError):
                await self.conn.request("abort", timeout=8)
            if not turn.done():
                turn.set_result({"aborted": True})
            return "已停止当前回合"
        return "当前没有运行中的任务"

    async def rename_thread(self, thread_id: str, name: str) -> str:
        clean = " ".join(str(name or "").split())[:100]
        if not clean:
            raise ValueError("会话名称不能为空")
        native = native_thread_id(thread_id)
        self.thread = update(native, title=clean)
        if self.conn is not None and not self.conn.reader.done():
            with contextlib.suppress(RuntimeError, TimeoutError):
                await self.conn.request("set_session_name", name=clean, timeout=8)
        return clean

    async def archive_thread(self, thread_id: str) -> str:
        native = native_thread_id(thread_id)
        await self.disconnect()
        update(native, archived=1)
        return provider_sid(PROVIDER, native)

    def token_usage_snapshot(self) -> dict[str, Any] | None:
        thread = self.thread
        if thread is None:
            return None
        path = file_for_safe(thread)
        if path is None:
            return None
        usage = usage_of(path)
        if usage is None:
            return None
        usage["context"] = context_window(thread.model)
        return usage

    async def disconnect(self) -> None:
        connection, self.conn = self.conn, None
        if connection is not None:
            await connection.close()

    def close(self) -> None:
        conn = self.conn
        self.conn = None
        if conn is not None:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                loop = None
            if loop is not None:
                loop.create_task(conn.close())
            else:
                asyncio.run(conn.close())


# ── 进程池 ────────────────────────────────────────────────────────────────────


class RuntimePool:
    """会话 → 客户端。超过上限或空闲太久就释放，页面关闭时整体清空。"""

    def __init__(
        self,
        settings_for: Any = None,
        limit: int = MAX_PROCESSES,
        idle: float = IDLE_SECONDS,
    ) -> None:
        self._settings_for = settings_for
        self._limit = limit
        self._idle = idle
        self.items: dict[str, PirustService] = {}

    def __contains__(self, sid: object) -> bool:
        return sid in self.items

    def get(self, sid: str) -> PirustService | None:
        return self.items.get(sid)

    def acquire(self, sid: str) -> PirustService:
        """取该会话的客户端；已有则沿用它当前的工作目录与模型设置。"""
        if self._settings_for is None:
            raise RuntimeError("进程池还没有绑定设置来源")
        self._evict()
        service = self.items.get(sid)
        settings = self._settings_for(sid)
        if service is None:
            while len(self.items) >= self._limit:
                idle = [
                    (key, value) for key, value in self.items.items() if not value.busy
                ]
                if not idle:
                    raise RuntimeError("运行器已满，请等当前会话完成")
                oldest = max(idle, key=lambda pair: pair[1].idle_seconds())
                self.drop(oldest[0])
            service = PirustService(settings)
            self.items[sid] = service
            return service
        service.touch()
        service.settings.cwd = settings.cwd
        service.settings.model = settings.model
        service.settings.thinking = settings.thinking
        if settings.thread_id:
            service.settings.thread_id = settings.thread_id
        return service

    def put(self, sid: str, service: PirustService) -> None:
        self.items[sid] = service

    def drop(self, sid: str) -> PirustService | None:
        service = self.items.pop(sid, None)
        if service is not None:
            _close_quietly(service)
        return service

    def transfer(self, old_sid: str, new_sid: str) -> None:
        if old_sid in self.items and new_sid not in self.items:
            self.items[new_sid] = self.items.pop(old_sid)

    def close(self) -> None:
        for service in list(self.items.values()):
            _close_quietly(service)
        self.items.clear()

    def _evict(self) -> None:
        for sid, service in list(self.items.items()):
            if not service.busy and service.idle_seconds() >= self._idle:
                self.drop(sid)


def _close_quietly(service: Any) -> None:
    close = getattr(service, "close", None)
    if not callable(close):
        return
    with contextlib.suppress(RuntimeError, OSError):
        close()


def _tool_output(event: dict) -> str:
    """工具结果的字段名各版本不同，这里按优先级取最像正文的那个。"""
    for key in ("result", "output", "content", "stdout", "text"):
        value = event.get(key)
        if isinstance(value, str) and value.strip():
            return value[:8000]
        if isinstance(value, (dict, list)):
            return json.dumps(value, ensure_ascii=False)[:8000]
    return ""


# ── 图片编码 ──────────────────────────────────────────────────────────────────


def load_images(paths: list[str]) -> list[dict]:
    import base64

    mimes = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
        ".gif": "image/gif",
    }
    out = []
    for raw in paths:
        path = Path(raw)
        if not path.is_file():
            continue
        mime = mimes.get(path.suffix.lower())
        if not mime:
            continue
        out.append(
            {
                "type": "image",
                "mimeType": mime,
                "data": base64.b64encode(path.read_bytes()).decode("ascii"),
            }
        )
    return out
