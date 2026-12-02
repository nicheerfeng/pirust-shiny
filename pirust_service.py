"""把 pi-rust 的 JSONL RPC 适配成参考项目 app.py 需要的 Agent 服务接口。

接口对齐参考项目的 PiAgentService：
    list_thread_summaries / ui_options / model_supports_images
    start / resume_thread / read_thread_messages / stream_turn_items
    interrupt / rename_thread / archive_thread
    token_usage_snapshot / read_thread_token_usage
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator

import pirust_history as history
import pirust_models as models
from pirust_bridge import PiConnection
from pirust_config import MAX_FRAME, SESSIONS, workspace_path


# ──────────────────────────────────────────────────────────────────────────────
# 摘要结构（对齐参考项目的 AgentThreadSummary 字段）
# ──────────────────────────────────────────────────────────────────────────────

@dataclass
class ThreadSummary:
    thread_id: str
    title: str
    preview: str = ""
    cwd: str = ""
    source: str = "pi-rust"
    updated_at: str = ""
    provider: str = "pi-rust"
    source_kind: str = "pi"
    parent_thread_id: str = ""


def provider_sid(provider: str, native_id: str) -> str:
    return f"{provider}:{native_id}"


def native_thread_id(sid: str, provider: str = "pi-rust") -> str:
    prefix = f"{provider}:"
    return sid[len(prefix):] if sid.startswith(prefix) else sid


# ──────────────────────────────────────────────────────────────────────────────
# 设置
# ──────────────────────────────────────────────────────────────────────────────

@dataclass
class PirustSettings:
    cwd: str
    model: str = ""
    thinking: str = ""
    thread_id: str = ""


# ──────────────────────────────────────────────────────────────────────────────
# 会话文件与 token 统计
# ──────────────────────────────────────────────────────────────────────────────

def _entries(path: Path) -> list[dict]:
    out: list[dict] = []
    with path.open("rb") as handle:
        while line := handle.readline(MAX_FRAME + 1):
            if len(line) > MAX_FRAME:
                break
            try:
                entry = json.loads(line)
            except (ValueError, UnicodeError):
                continue
            if isinstance(entry, dict) and entry.get("type") != "session":
                out.append(entry)
    return out


def _usage_of(path: Path) -> dict[str, Any] | None:
    """读取当前分支最后一条带 usage 的助手消息。"""
    last: dict[str, Any] | None = None
    used = 0
    inp = out = cache_read = cache_write = 0
    for entry in _entries(path):
        message = entry.get("message")
        if not isinstance(message, dict) or message.get("role") != "assistant":
            continue
        usage = message.get("usage")
        if not isinstance(usage, dict):
            continue
        inp += int(usage.get("input") or 0)
        out += int(usage.get("output") or 0)
        cache_read += int(usage.get("cacheRead") or 0)
        cache_write += int(usage.get("cacheWrite") or 0)
        turn_input = int(usage.get("input") or 0)
        turn_output = int(usage.get("output") or 0)
        turn_cache = int(usage.get("cacheRead") or 0) + int(usage.get("cacheWrite") or 0)
        last = {
            "input": turn_input,
            "output": turn_output,
            "totalTokens": int(usage.get("totalTokens") or 0) or turn_input + turn_output,
        }
        if turn_input + turn_output + turn_cache:
            used = turn_input + turn_cache + turn_output
    if last is None:
        return None
    return {
        "used": used,
        "last": last,
        "total": {
            "input": inp,
            "output": out,
            "cacheRead": cache_read,
            "cacheWrite": cache_write,
            "totalTokens": inp + out,
        },
    }


def _context_window(model_key: str) -> int:
    provider, _, model_id = str(model_key or "").partition("/")
    for item in models.public_catalog():
        if item["provider"] == provider and item["id"] == model_id:
            return int(item.get("contextWindow") or 0)
    return 0


def _message_to_items(message: dict) -> list[dict]:
    """把存档消息转成参考项目 read_thread_messages 的结构。"""
    role = str(message.get("role") or "")
    if role not in {"user", "assistant"}:
        return []
    text, thinking, _ = history.message_blocks(message)
    images: list[dict] = []
    content = message.get("content")
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and block.get("type") == "image":
                images.append({"name": "图片", "kind": "image", "url": "", "path": ""})
    if not text and not images:
        return []
    item: dict[str, Any] = {"role": role, "text": text or f"[{len(images)} 张图片]", "status": "done"}
    if images:
        item["attachments"] = images
    return [item]


# ──────────────────────────────────────────────────────────────────────────────
# 服务
# ──────────────────────────────────────────────────────────────────────────────

class PirustService:
    def __init__(self, settings: PirustSettings) -> None:
        self.settings = settings
        self.conn: PiConnection | None = None
        self.thread: history.Thread | None = None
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
        options: dict[str, str] = {}
        for item in models.public_catalog():
            key = f'{item["provider"]}/{item["id"]}'
            options[key] = f'{item["name"]} · {item["provider"]}'
        default_model = models.resolve_model("")
        default_thinking = models.recent()["thinking"] or "medium"
        return options, default_model, default_thinking

    @staticmethod
    def model_supports_images(model_key: str) -> bool:
        provider, _, model_id = str(model_key or "").partition("/")
        return any(
            item["provider"] == provider and item["id"] == model_id and item["vision"]
            for item in models.public_catalog()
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
        for thread in history.threads():
            if cwd and Path(thread.cwd).resolve() != Path(cwd).resolve():
                continue
            if thread.archived:
                continue
            if keyword and keyword not in thread.title.lower() and keyword not in thread.id.lower():
                continue
            rows.append(ThreadSummary(
                thread_id=provider_sid("pi-rust", thread.id),
                title=thread.title,
                preview=thread.title,
                cwd=thread.cwd,
                updated_at=str(int(thread.updated)),
                parent_thread_id="",
            ))
            if len(rows) >= limit:
                break
        return rows

    @staticmethod
    def list_archived(cwd: str = "") -> list[ThreadSummary]:
        rows = []
        for thread in history.threads():
            if not thread.archived:
                continue
            if cwd and Path(thread.cwd).resolve() != Path(cwd).resolve():
                continue
            rows.append(ThreadSummary(
                thread_id=provider_sid("pi-rust", thread.id),
                title=thread.title, preview=thread.title, cwd=thread.cwd,
                updated_at=str(int(thread.updated)),
            ))
        return rows

    @staticmethod
    def read_thread_token_usage(thread_id: str, *, cwd: str = "", session_dir: str = "") -> dict | None:
        try:
            thread = history.get(native_thread_id(thread_id))
            path = history.file_for(thread)
        except (ValueError, OSError):
            return None
        if path is None:
            return None
        usage = _usage_of(path)
        if usage is None:
            return None
        usage["context"] = _context_window(thread.model)
        return usage

    # ── 生命周期 ──────────────────────────────────────────────────────────────

    def touch(self) -> None:
        self.last_used_at = time.monotonic()

    def idle_seconds(self) -> float:
        return time.monotonic() - self.last_used_at

    def _thread_row(self) -> history.Thread:
        if self.thread is not None:
            return self.thread
        native = native_thread_id(self.settings.thread_id)
        if native:
            self.thread = history.get(native)
            return self.thread
        self.thread = history.create(workspace_path(self.settings.cwd), self.settings.model, self.settings.thinking)
        self.settings.thread_id = provider_sid("pi-rust", self.thread.id)
        return self.thread

    async def _connect(self) -> PiConnection:
        if self.conn is not None and not self.conn.reader.done():
            return self.conn
        thread = self._thread_row()
        self._cwd = Path(thread.cwd)
        directory = history.directory(thread)
        directory.mkdir(parents=True, exist_ok=True)
        path = history.file_for(thread)
        self._events = asyncio.Queue()
        conn = PiConnection.start(
            self._cwd, directory, thread.id, path,
            self._on_event, self._on_disconnect,
        )
        self.conn = conn
        state = await conn.request("get_state", timeout=30)
        if state.get("sessionId") != thread.id:
            await conn.close()
            self.conn = None
            raise RuntimeError("Pi Rust 返回了不同的会话标识")
        self.catalog = self._catalog(await conn.request("get_available_models"))
        available = {f'{i["provider"]}/{i["id"]}' for i in self.catalog}

        # 模型：会话自身 → 最近使用 → 列表第一个
        target = thread.model if thread.model in available else ""
        if not target:
            latest = models.recent()["model"]
            target = latest if latest in available else ""
        if not target and self.catalog:
            first = self.catalog[0]
            target = f'{first["provider"]}/{first["id"]}'
        if target:
            provider, _, model_id = target.partition("/")
            await conn.request("set_model", provider=provider, modelId=model_id)
            if thread.model != target:
                self.thread = history.update(thread.id, model=target)

        # 思考等级：会话自身 → 最近使用 → 第一个可用
        self.levels = await self._levels(conn)
        level = models.resolve_thinking(thread.thinking, self.levels)
        if level:
            await conn.request("set_thinking_level", level=level)
            if thread.thinking != level:
                self.thread = history.update(thread.id, thinking=level)

        self._bind_file(state)
        models.remember(self.thread.model, self.thread.thinking)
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
        if path.parent != history.directory(self.thread) or path.suffix != ".jsonl":
            raise ValueError("Pi Rust 返回的存档位置超出会话目录")
        if path.is_file():
            history.checked_file(self.thread, path)
            if self.thread.file != path.name:
                self.thread = history.update(self.thread.id, file=path.name)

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
        self.settings.thread_id = provider_sid("pi-rust", native)
        self.thread = history.get(native)
        if self.conn is not None:
            await self.conn.close()
            self.conn = None
        await self._connect()
        return self.settings.thread_id

    async def read_thread_messages(self) -> list[dict]:
        thread = self._thread_row()
        path = history.file_for(thread)
        if path is None:
            return []
        items: list[dict] = []
        for entry in _entries(path):
            message = entry.get("message")
            if isinstance(message, dict):
                items.extend(_message_to_items(message))
        return items

    async def stream_turn_items(
        self, prompt: str, image_paths: list[str] | None = None
    ) -> AsyncIterator[tuple[str, Any]]:
        conn = await self._connect()
        if self._events is None:
            raise RuntimeError("事件队列未初始化")
        thread = self._thread_row()
        selected = next(
            (i for i in self.catalog if f'{i["provider"]}/{i["id"]}' == thread.model), None
        )
        if image_paths and selected is not None and not selected["vision"]:
            raise ValueError("当前模型不支持图片，请切换到支持图片的模型")

        images = await asyncio.to_thread(_load_images, image_paths or [])
        self._assistant_text = ""
        self._turn = asyncio.get_running_loop().create_future()
        await conn.request("prompt", message=prompt, images=images)

        try:
            while True:
                if self._turn.done():
                    break
                try:
                    event = await asyncio.wait_for(self._events.get(), timeout=0.25)
                except TimeoutError:
                    continue
                kind = event.get("type")
                if kind == "__disconnected__":
                    yield "event", {"kind": "progress", "line": event.get("error", "运行器已断开")}
                    break
                if kind == "message_update":
                    delta = event.get("assistantMessageEvent") or {}
                    if isinstance(delta, dict) and delta.get("type") == "text_delta":
                        chunk = str(delta.get("delta") or "")
                        if chunk:
                            self._assistant_text += chunk
                            yield "delta", chunk
                elif kind == "message_end":
                    message = event.get("message") or {}
                    if isinstance(message, dict) and message.get("role") == "assistant":
                        text, _, _ = history.message_blocks(message)
                        if text:
                            self._assistant_text = text
                        usage = message.get("usage")
                        if isinstance(usage, dict):
                            self.usage = {
                                k: int(v) for k, v in usage.items()
                                if k in {"input", "output", "totalTokens"} and isinstance(v, (int, float))
                            }
                elif kind == "tool_execution_start":
                    yield "event", {
                        "kind": "tool",
                        "line": f'{event.get("toolName") or "工具"} 开始执行',
                    }
                elif kind == "tool_execution_end":
                    yield "event", {
                        "kind": "tool",
                        "line": f'{event.get("toolName") or "工具"} 执行完成',
                    }
                elif kind in {"auto_compaction_start", "compaction_start"}:
                    yield "event", {"kind": "progress", "line": "正在压缩上下文"}
                elif kind in {"auto_retry_start"}:
                    yield "event", {"kind": "progress", "line": "正在重试模型请求"}
                elif kind == "run_limit":
                    yield "event", {"kind": "progress", "line": "已达到本轮运行限制"}
                elif kind == "agent_settled":
                    if self._turn is not None and not self._turn.done():
                        self._turn.set_result(event)
                    break
                elif kind == "prompt_result" and event.get("agentInvoked") is False:
                    if self._turn is not None and not self._turn.done():
                        self._turn.set_result(event)
                    break

            if not self.conn.reader.done():
                try:
                    state = await asyncio.wait_for(self.conn.request("get_state"), timeout=8)
                    self._bind_file(state)
                except Exception:
                    pass
            if self._assistant_text.strip():
                yield "final", self._assistant_text.strip()
            yield "event", {"kind": "completed", "line": "回合完成"}
        finally:
            self._turn = None
            self.touch()

    async def set_model(self, model: str) -> None:
        """切换当前会话模型，并记为最近使用。"""
        provider, separator, model_id = str(model or "").partition("/")
        if not separator:
            raise ValueError("模型标识无效")
        conn = await self._connect()
        await conn.request("set_model", provider=provider, modelId=model_id)
        if self.thread is not None:
            self.thread = history.update(self.thread.id, model=model)
        models.remember(model, self.thread.thinking if self.thread else "")

    async def set_thinking(self, level: str) -> None:
        """切换当前会话思考等级，并记为最近使用。"""
        conn = await self._connect()
        levels = self.levels or await self._levels(conn)
        if level not in levels:
            raise ValueError("当前模型不支持该思考等级")
        await conn.request("set_thinking_level", level=level)
        if self.thread is not None:
            self.thread = history.update(self.thread.id, thinking=level)
        models.remember(self.thread.model if self.thread else "", level)

    async def interrupt(self) -> str:
        if self.conn is not None and self._turn is not None and not self._turn.done():
            try:
                await self.conn.request("abort", timeout=8)
            except Exception:
                pass
            if not self._turn.done():
                self._turn.set_result({"aborted": True})
            return "已停止当前回合"
        return "当前没有运行中的任务"

    async def rename_thread(self, thread_id: str, name: str) -> str:
        clean = " ".join(str(name or "").split())[:100]
        if not clean:
            raise ValueError("会话名称不能为空")
        native = native_thread_id(thread_id)
        self.thread = history.update(native, title=clean)
        if self.conn is not None and not self.conn.reader.done():
            try:
                await self.conn.request("set_session_name", name=clean, timeout=8)
            except Exception:
                pass
        return clean

    async def archive_thread(self, thread_id: str) -> str:
        native = native_thread_id(thread_id)
        if self.conn is not None:
            await self.conn.close()
            self.conn = None
        history.update(native, archived=1)
        return provider_sid("pi-rust", native)

    def token_usage_snapshot(self) -> dict[str, Any] | None:
        thread = self.thread
        if thread is None:
            return None
        path = history.file_for_safe(thread)
        if path is None:
            return None
        usage = _usage_of(path)
        if usage is None:
            return None
        usage["context"] = _context_window(thread.model)
        return usage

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


def _load_images(paths: list[str]) -> list[dict]:
    import base64

    mimes = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
             ".webp": "image/webp", ".gif": "image/gif"}
    out = []
    for raw in paths:
        path = Path(raw)
        if not path.is_file():
            continue
        mime = mimes.get(path.suffix.lower())
        if not mime:
            continue
        out.append({
            "type": "image",
            "mimeType": mime,
            "data": base64.b64encode(path.read_bytes()).decode("ascii"),
        })
    return out
