"""状态层：一次浏览器会话的全部响应式状态、进程池与回合操作。

约定：
    - 所有 reactive.value 只在这里创建，事件层只能通过 wb.<字段> 访问；
    - 回合的三段（开始 / 流式 / 收尾）都在这里，事件层只负责触发；
    - 推送前端的六种动作集中在 push_renderer。
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from sqlite3 import Error as SQLiteError
from typing import Any

from shiny import Inputs, Outputs, Session, reactive, ui

from .api import attachment_url
from .agent import (
    PirustService,
    PirustSettings,
    RuntimePool,
    native_thread_id,
    provider_sid,
)
from .config import (
    appearance,
    binary_problem,
    split_projects_by_service_root,
    projects,
    public_catalog,
    recent,
    recent_thread,
    remember_thread,
    resolve_model,
)
from .data import get as get_thread
from .data import read_thread_messages, sync_entry_ids, update as update_thread
from .kernel import workspace_path
from .skills import list_skills
from .transcript import ChatRuntime, ThreadMeta


def _int(value: object, default: int = 0) -> int:
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return default


@dataclass
class Defaults:
    """启动时算好的默认值，之后由用户操作覆盖。"""

    cwd: str
    model: str
    thinking: str
    thread_list_limit: int = 200


def meta_from_summary(item: Any) -> ThreadMeta:
    return ThreadMeta(
        sid=item.thread_id,
        title=item.title or item.preview or item.thread_id,
        cwd=item.cwd,
        source=item.source,
        updated_at=item.updated_at,
        parent_thread_id=item.parent_thread_id,
        source_kind=item.source_kind,
        provider=item.provider,
    )


class Workbench:
    # 初始化单浏览器会话的运行状态及设置版本。
    def __init__(
        self,
        input: Inputs,
        output: Outputs,
        session: Session,
        defaults: Defaults,
        thinking_options: list[str],
    ) -> None:
        self.input = input
        self.output = output
        self.session = session
        self.defaults = defaults
        self.thinking_options = thinking_options

        self.runtime = ChatRuntime()
        self.pool = RuntimePool(self.service_settings)
        self.runtime.pool = self.pool

        # ── 响应式状态 ────────────────────────────────────────────────────────
        visible, _ = split_projects_by_service_root()
        current = next((item["path"] for item in visible if Path(item["path"]) == Path(defaults.cwd) and Path(item["path"]).is_dir()), "")
        self.project_cwd = reactive.value(current)
        self.thread_list = reactive.value([])
        self.archived_list = reactive.value([])
        self.active_sid = reactive.value("")
        self.active_title = reactive.value("新会话")
        self.project_collapsed = reactive.value(frozenset())
        self.threads_expanded = reactive.value(False)
        self.threads_loading = reactive.value(True)
        self.settings_open = reactive.value(False)
        self.settings_status = reactive.value("")
        self.settings_revision = reactive.value(0)
        self.expanded_provider = ""  # 最近保存后保持展开的服务商名称
        self.sidebar_revision = reactive.value(0)
        # 项目/服务根目录选择器（进程内浏览，不弹系统对话框）
        self.picker_open = reactive.value(False)
        self.picker_mode = reactive.value("project")  # "project" | "service_root"
        self.picker_path = reactive.value("")
        self.picker_parent = reactive.value("")
        self.picker_dirs = reactive.value([])
        self.picker_drives = reactive.value([])
        self.picker_error = reactive.value("")
        self.branch_panel = reactive.value(None)
        self.skills_open = reactive.value(False)
        self.skills_revision = reactive.value(0)
        self.skills_filter = reactive.value("all")  # "all" | "global" | "project"
        self.skill_doc = reactive.value(None)  # dict | None
        self.side_mode = reactive.value("chat")  # "chat" | "files"
        self.ft_revision = reactive.value(0)
        self.queued: dict[str, list[tuple[str, list[dict], str]]] = {}
        self._closed = False

        self.control_values = {"model": defaults.model, "effort": defaults.thinking}

    # ── 读值 ──────────────────────────────────────────────────────────────────

    def read(self, value: reactive.Value[Any]) -> Any:
        """在非响应式上下文里取值，避免打断 flush。"""
        with reactive.isolate():
            return value.get()

    def input_value(self, input_id: str, default: str = "") -> str:
        """读一个可能尚未存在的输入，并保留响应式依赖（供输出函数使用）。"""
        try:
            value = getattr(self.input, input_id)()
        except Exception:
            return default
        return str(value or default)

    def read_input(self, input_id: str, default: str = "") -> str:
        """读一个可能还没被客户端发送过的输入。"""
        try:
            with reactive.isolate():
                value = getattr(self.input, input_id)()
        except Exception:
            return default
        return str(value or default)

    def notify(
        self, text: str, *, kind: str = "auto", duration: float | None = None
    ) -> None:
        """统一向页面右下角发送非阻塞通知，取代侧栏底部状态行。"""
        msg = str(text or "").strip()
        if not msg or self._closed:
            return
        resolved = kind
        if resolved == "auto":
            if any(token in msg for token in ("失败", "错误")):
                resolved = "error"
            elif any(token in msg for token in ("无法", "请先", "请等", "不在", "最多", "正在运行", "缺少", "不可用")):
                resolved = "warning"
            else:
                resolved = "message"
        if duration is None:
            resolved_duration = (
                5.0 if resolved == "error" else (3.5 if resolved == "warning" else 2.5)
            )
        else:
            resolved_duration = duration
        with contextlib.suppress(RuntimeError, ValueError, AttributeError):
            ui.notification_show(
                msg, duration=resolved_duration, type=resolved, session=self.session
            )

    def touch_sidebar(self) -> None:
        self.sidebar_revision.set(self.read(self.sidebar_revision) + 1)

    def touch_file_tree(self) -> None:
        self.ft_revision.set(self.read(self.ft_revision) + 1)

    def touch_skills(self) -> None:
        self.skills_revision.set(self.read(self.skills_revision) + 1)

    async def push_skill_catalog(self) -> None:
        cwd = str(self.read(self.project_cwd) or "")
        entries = await asyncio.to_thread(list_skills, cwd)
        items = [
            {
                "name": item.name,
                "path": item.path,
                "description": item.description,
                "source": item.source,
                "sourceLabel": item.source_label,
                "enabled": item.enabled,
            }
            for item in entries
        ]
        await self.session.send_custom_message("pr_skill_catalog", {"items": items})

    # ── 会话列表 ──────────────────────────────────────────────────────────────

    # 读取会话索引，不访问响应式值，可在线程中调用。
    def _read_thread_lists(self) -> tuple[list[ThreadMeta], list[ThreadMeta]]:
        items = PirustService.list_thread_summaries(
            limit=self.defaults.thread_list_limit
        )
        archived = PirustService.list_archived()
        return (
            [meta_from_summary(item) for item in items],
            [meta_from_summary(item) for item in archived],
        )

    # 提交已读取的列表，并保留内存中仍未发送的草稿。
    def _apply_thread_lists(
        self, metas: list[ThreadMeta], archived_metas: list[ThreadMeta]
    ) -> None:
        drafts = [
            meta
            for meta in self.read(self.thread_list)
            if meta.sid.startswith("draft:") and meta.sid in self.runtime.loaded_sessions
        ]
        self.thread_list.set([*drafts, *metas])
        self.archived_list.set(archived_metas)
        for meta in [*metas, *archived_metas]:
            if meta.sid and meta.sid not in self.runtime.loaded_sessions:
                self.runtime.set_meta(meta)
        self.threads_loading.set(False)

    # 在侧栏交互中同步更新会话列表，不再向侧栏写入统计条数。
    def refresh_threads(self) -> None:
        metas, archived = self._read_thread_lists()
        self._apply_thread_lists(metas, archived)

    # ── 客户端 ────────────────────────────────────────────────────────────────

    def projects(self) -> list[dict]:
        """侧栏要显示的项目列表；只读配置，不缓存。"""
        return projects()

    def service_settings(self, sid: str) -> PirustSettings:
        meta = self.runtime.thread_meta.get(sid)
        cwd = meta.cwd if meta and meta.cwd else self.read(self.project_cwd)
        return PirustSettings(
            cwd=str(Path(cwd)),
            model=self.read_input("pr_model", self.control_values["model"]),
            thinking=self.read_input("pr_effort", self.control_values["effort"]),
            thread_id="" if sid.startswith("draft:") else sid,
        )

    def service(self, sid: str) -> PirustService:
        return self.pool.acquire(sid)

    async def call(self, service: Any, method: str, *args: Any) -> Any:
        function = getattr(service, method)
        if inspect.iscoroutinefunction(function):
            return await function(*args)
        return await asyncio.to_thread(function, *args)

    def snapshot_for(self, sid: str) -> dict[str, Any] | None:
        """只在该 sid 上取用量，不读响应式，可在后台线程里调用。"""
        if not sid or sid.startswith("draft:"):
            return None
        service = self.pool.get(sid)
        snapshot = service.token_usage_snapshot() if service is not None else None
        if snapshot is None:
            snapshot = PirustService.read_thread_token_usage(sid)
        return snapshot

    # ── 推送 ──────────────────────────────────────────────────────────────────

    async def push_renderer(
        self,
        op: str,
        *,
        sid: str = "",
        html_block: str = "",
        token: str = "",
        turn_id: str = "",
        placeholder_text: str = "",
        clear_stream: bool = False,
    ) -> None:
        await self.session.send_custom_message(
            "pr_chat_renderer",
            {
                "op": op,
                "sid": sid,
                "html": html_block,
                "token": token,
                "turn_id": turn_id,
                "clear_stream": bool(clear_stream),
                "host_id": "pr_chat_renderer_host",
                "placeholder_id": "pr_chat_renderer_placeholder",
                "placeholder_text": placeholder_text,
            },
        )

    async def push_model_catalog(self) -> None:
        items = [
            {
                "key": f"{i['provider']}/{i['id']}",
                "name": i["name"],
                "provider": i["provider"],
                "id": i["id"],
            }
            for i in public_catalog()
        ]
        ui.update_select(
            "pr_model",
            choices={entry["key"]: entry["name"] for entry in items},
            session=self.session,
        )
        await self.session.send_custom_message("pr_model_catalog", {"items": items})

    @staticmethod
    def draft_key(sid: str, cwd: str) -> str:
        return sid if sid and not sid.startswith("draft:") else f"draft:{cwd}"

    async def push_compose_state(self) -> None:
        sid = self.read(self.active_sid)
        await self.session.send_custom_message(
            "pr_chat_compose",
            {
                "button_id": "pr_chat_compose_action",
                "generating": bool(sid and self.runtime.is_generating(sid)),
                "waiting": False,
                "connected": True,
                "writable": True,
                "has_thread": bool(sid),
                "draft": bool(sid and sid.startswith("draft:")),
            },
        )
        queued_rows = []
        for idx, (q_text, q_atts, _) in enumerate(self.queued.get(sid, [])):
            summary = " ".join(str(q_text or "").split())[:44]
            if not summary:
                summary = f"[{len(q_atts)} 个附件]"
            elif q_atts:
                summary = f"{summary} (+{len(q_atts)}附件)"
            thumb = ""
            for att in q_atts or []:
                if isinstance(att, dict) and att.get("kind") == "image":
                    thumb = attachment_url(str(att.get("path") or ""))
                    if thumb:
                        break
            row_payload: dict[str, Any] = {"idx": idx, "label": summary}
            if thumb:
                row_payload["thumb"] = thumb
            queued_rows.append(row_payload)
        await self.session.send_custom_message(
            "pr_draft",
            {
                "key": self.draft_key(sid, self.read(self.project_cwd)),
                "queued": len(queued_rows),
                "queued_items": queued_rows,
            },
        )
        if sid and not self._closed:
            asyncio.create_task(self.push_context_usage(sid))

    # 计算当前输入栏的用量，仅在仍选中该会话时发送结果。
    async def push_context_usage(self, sid: str) -> None:
        label = ""
        detail = ""
        if sid and not sid.startswith("draft:"):
            try:
                snapshot = await asyncio.to_thread(self.snapshot_for, sid)
            except (RuntimeError, OSError, ValueError):
                snapshot = None
            if snapshot:
                used = _int(snapshot.get("used")) or _int(
                    (snapshot.get("last") or {}).get("totalTokens")
                )
                context = _int(snapshot.get("context"))
                last = _int((snapshot.get("last") or {}).get("totalTokens"))
                cumulative = _int((snapshot.get("total") or {}).get("totalTokens"))
                compacted = _int(snapshot.get("compactions"))
                detail = f"本轮 {last:,} · 累计 {cumulative:,} · 上限 {context:,} · 压缩 {compacted} 次"
                cost = snapshot.get("cost")
                if isinstance(cost, (float, int)):
                    detail += f" · 累计费用 ${cost:.4f}"
                if context > 0 and used > 0:
                    ratio = used / context * 100
                    label = "<1%" if ratio < 1 else f"{min(100, round(ratio))}%"
        if not self._closed and self.read(self.active_sid) == sid:
            await self.session.send_custom_message(
                "pr_compose_extra", {"context": label, "detail": detail}
            )

    # ── 会话切换 ──────────────────────────────────────────────────────────────

    # 切换会话时只读取缓存或原生存档，发送消息时才连接运行器。
    async def activate(self, sid: str) -> None:
        if not sid:
            return
        row = None
        row_error = None
        if not sid.startswith("draft:"):
            try:
                row = await asyncio.to_thread(get_thread, native_thread_id(sid))
            except (ValueError, OSError, SQLiteError) as exc:
                row_error = exc
        meta = self.runtime.thread_meta.get(sid)
        self.active_title.set(meta.title if meta else row.title if row else "新会话")
        self.active_sid.set(sid)
        if row is not None:
            if row.cwd:
                self.project_cwd.set(row.cwd)
            if row.model and row.model != self.read_input("pr_model"):
                ui.update_select("pr_model", selected=row.model, session=self.session)
            if row.thinking and row.thinking != self.read_input("pr_effort"):
                ui.update_select("pr_effort", selected=row.thinking, session=self.session)
            with contextlib.suppress(OSError, ValueError):
                await asyncio.to_thread(remember_thread, sid)
        if sid in self.runtime.loaded_sessions:
            await self.push_renderer(
                "hydrate", sid=sid, html_block=self.runtime.session_html(sid)
            )
            await self.push_renderer("switch", sid=sid)
        else:
            self.runtime.mark_loading(sid)
            await self.push_renderer("switch", placeholder_text="正在载入会话…")
            try:
                if row_error is not None:
                    raise row_error
                messages = await asyncio.to_thread(read_thread_messages, row) if row else []
                html_block = self.runtime.load_history(sid, messages)
            except Exception as exc:
                self.notify(f"会话恢复失败：{exc}", kind="error")
                html_block = self.runtime.load_history(
                    sid, [{"role": "assistant", "content": f"会话恢复失败：{exc}"}]
                )
            await self.push_renderer("hydrate", sid=sid, html_block=html_block)
            await self.push_renderer("switch", sid=sid)
        self.touch_sidebar()
        await self.push_compose_state()
        with contextlib.suppress(RuntimeError, ValueError):
            await self.push_skill_catalog()

    async def create_thread(self, target_cwd: str | None = None) -> str:
        sid = f"draft:{uuid.uuid4().hex[:10]}"
        title = "新会话"
        raw_cwd = target_cwd or self.read(self.project_cwd)
        if not raw_cwd:
            raise ValueError("请先选择或添加项目")
        path = workspace_path(str(raw_cwd))
        visible, _ = split_projects_by_service_root()
        if not any(Path(item["path"]).resolve() == path for item in visible):
            raise ValueError("项目已不可用，请重新选择项目")
        cwd = str(path)
        self.project_cwd.set(cwd)
        meta = ThreadMeta(sid, title, cwd=cwd, source="draft", provider="pi-rust")
        self.runtime.set_meta(meta)
        self.runtime.message_cache[sid] = []
        self.runtime.loaded_sessions.add(sid)
        self.thread_list.set([meta, *self.read(self.thread_list)])
        self.active_sid.set(sid)
        self.active_title.set(title)
        with contextlib.suppress(ValueError, RuntimeError):
            ui.update_select(
                "pr_model", selected=resolve_model(""), session=self.session
            )
            recent_thinking = recent()["thinking"]
            if recent_thinking and recent_thinking in self.thinking_options:
                ui.update_select(
                    "pr_effort", selected=recent_thinking, session=self.session
                )
        await self.push_renderer("hydrate", sid=sid, html_block="")
        await self.push_renderer("switch", sid=sid)
        await self.push_compose_state()
        with contextlib.suppress(RuntimeError, ValueError):
            await self.push_skill_catalog()
        self.touch_sidebar()
        return sid

    async def promote_draft(self, sid: str) -> str:
        if not sid.startswith("draft:"):
            return sid
        service = self.service(sid)
        await self.call(service, "start")
        real = service.settings.thread_id
        if not real or real == sid:
            return sid
        meta = self.runtime.thread_meta.get(sid)
        self.runtime.migrate_session(sid, real)
        title = meta.title if meta else "新会话"
        self.runtime.set_meta(
            ThreadMeta(real, title, cwd=self.read(self.project_cwd), provider="pi-rust")
        )
        self.active_sid.set(real)
        self.active_title.set(title)
        with contextlib.suppress(OSError, ValueError):
            await asyncio.to_thread(remember_thread, real)
        self.runtime.unmark_loading(sid)
        await self.push_renderer("remove", sid=sid)
        self.refresh_threads()
        self.touch_sidebar()
        return real

    # ── 回合 ──────────────────────────────────────────────────────────────────

    # 准备会话并登记新回合，流式输出交由后台任务执行。
    async def start_turn(
        self,
        sid: str,
        text: str,
        attachments: list[dict],
        *,
        prompt: str | None = None,
    ) -> None:
        sid = await self.promote_draft(sid)
        if self.read(self.active_sid) != sid or sid not in self.runtime.loaded_sessions:
            await self.activate(sid)
        if self.runtime.thread_title(sid) in {"新会话", "New thread"}:
            title = " ".join(text.split())[:48] or "附件会话"
            meta = self.runtime.thread_meta.get(sid) or ThreadMeta(
                sid, title, cwd=self.read(self.project_cwd), provider="pi-rust"
            )
            self.runtime.set_meta(
                ThreadMeta(
                    sid, title, cwd=meta.cwd, source="pi-rust", provider="pi-rust"
                )
            )
            self.active_title.set(title)
            service = self.pool.get(sid)
            with contextlib.suppress(ValueError, RuntimeError, OSError, SQLiteError):
                if service is not None:
                    await self.call(service, "rename_thread", sid, title)
                elif not sid.startswith("draft:"):
                    await asyncio.to_thread(update_thread, native_thread_id(sid), title=title)
        self._launch_turn(sid, text, attachments, prompt if prompt is not None else text)
        self.touch_sidebar()
        await self.push_compose_state()

    # 原地启动回合；排队消息复用此入口，不切换用户当前会话。
    def _launch_turn(
        self, sid: str, text: str, attachments: list[dict], prompt: str
    ) -> None:
        turn_id = uuid.uuid4().hex[:8]
        self.runtime.append_user_message(
            sid, text, turn_id, attachments=attachments
        )
        self.runtime.begin_process(sid, turn_id)
        self.runtime.mark_generating(sid)
        task = asyncio.create_task(self.run_turn(sid, prompt, turn_id, attachments))
        self.runtime.task_cache[sid] = task
        task.add_done_callback(
            lambda done: asyncio.create_task(self._finish_turn(sid, turn_id, done))
        )

    # 流式推送聊天正文，不在后台直接修改 Shiny 输出依赖。
    async def run_turn(
        self, sid: str, text: str, turn_id: str, attachments: list[dict]
    ) -> str | None:
        finalized = False
        try:
            turn_block = self.runtime.turn_html(sid, turn_id)
            if turn_block:
                await self.push_renderer("append", sid=sid, html_block=turn_block)
            service = self.service(sid)
            image_paths = [a["path"] for a in attachments if a.get("kind") == "image"]
            file_items = [a for a in attachments if a.get("kind") != "image"]
            prompt = text
            if file_items:
                prompt += "\n\n本轮上传的文件（按需读取）：\n" + "\n".join(
                    f"- {a.get('name') or Path(str(a['path'])).name}: {a['path']}"
                    for a in file_items
                )
            answer_parts: list[str] = []
            tool_started: dict[str, float] = {}
            last_think_patch = 0.0
            async for kind, item in service.stream_turn_items(prompt, image_paths):
                current_sid = service.settings.thread_id or sid
                if sid.startswith("draft:") and current_sid != sid:
                    current_sid = sid
                if kind == "thinking":
                    chunk = str(item or "")
                    if chunk:
                        self.runtime.append_thinking_delta(current_sid, turn_id, chunk)
                        now_m = time.monotonic()
                        if now_m - last_think_patch >= 0.12:
                            last_think_patch = now_m
                            await self.push_renderer(
                                "process_patch",
                                sid=current_sid,
                                turn_id=turn_id,
                                html_block=self.runtime.turn_process_html(
                                    current_sid, turn_id
                                ),
                            )
                    continue
                if kind == "thinking_done":
                    content = str(item or "").strip()
                    if content:
                        self.runtime.finalize_thinking(current_sid, turn_id, content)
                        last_think_patch = time.monotonic()
                        await self.push_renderer(
                            "process_patch",
                            sid=current_sid,
                            turn_id=turn_id,
                            html_block=self.runtime.turn_process_html(
                                current_sid, turn_id
                            ),
                        )
                    continue
                if kind == "narrative":
                    content = str(item or "").strip()
                    answer_parts.clear()
                    self.runtime.promote_streamed_narrative(
                        current_sid, turn_id, content
                    )
                    await self.push_renderer(
                        "process_patch",
                        sid=current_sid,
                        turn_id=turn_id,
                        html_block=self.runtime.turn_process_html(
                            current_sid, turn_id
                        ),
                        clear_stream=True,
                    )
                    continue
                if kind == "tool":
                    payload = item if isinstance(item, dict) else {}
                    name = str(payload.get("name") or "工具")
                    call_id = str(payload.get("id") or name)
                    if str(payload.get("phase") or "") == "start":
                        tool_started[call_id] = time.monotonic()
                        self.runtime.append_process_event(
                            current_sid,
                            turn_id,
                            "tool",
                            str(payload.get("line") or ""),
                            name,
                            {
                                "args": payload.get("args"),
                                "status": "pending",
                                "id": call_id,
                            },
                        )
                    else:
                        started = tool_started.pop(call_id, None)
                        elapsed = time.monotonic() - started if started else None
                        self.runtime.attach_tool_result(
                            current_sid,
                            turn_id,
                            name,
                            str(payload.get("result") or ""),
                            is_error=bool(payload.get("isError")),
                            elapsed=elapsed,
                            call_id=call_id,
                        )
                    await self.push_renderer(
                        "process_patch",
                        sid=current_sid,
                        turn_id=turn_id,
                        html_block=self.runtime.turn_process_html(
                            current_sid, turn_id
                        ),
                    )
                    continue
                if kind == "event":
                    event = item if isinstance(item, dict) else {"line": str(item)}
                    line = str(event.get("line") or "").strip()
                    event_kind = str(event.get("kind") or "progress")
                    if event_kind == "completed":
                        continue
                    if line:
                        self.runtime.append_process_event(
                            current_sid, turn_id, event_kind, line, "pi-rust"
                        )
                        await self.push_renderer(
                            "process_patch",
                            sid=current_sid,
                            turn_id=turn_id,
                            html_block=self.runtime.turn_process_html(
                                current_sid, turn_id
                            ),
                        )
                    continue
                if kind == "delta":
                    token = str(item or "")
                    if token:
                        answer_parts.append(token)
                        self.runtime.append_assistant_token(current_sid, token, turn_id)
                        await self.push_renderer(
                            "token", sid=current_sid, token=token, turn_id=turn_id
                        )
                    continue
                if kind == "final":
                    content = str(item or "")
                    if content:
                        final_html = self.runtime.finalize_assistant(
                            current_sid, content, turn_id
                        )
                        await self.push_renderer(
                            "finalize", sid=current_sid, html_block=final_html
                        )
                        finalized = True
                    continue

            answer = "".join(answer_parts).strip()
            if answer and not finalized:
                final_html = self.runtime.finalize_assistant(sid, answer, turn_id)
                await self.push_renderer("finalize", sid=sid, html_block=final_html)
            return None
        except Exception as exc:
            return f"回合失败：{exc}"

    # 成功、失败和取消都在 Shiny 锁内提交侧栏状态，不等下一次用户输入。
    async def _finish_turn(
        self, sid: str, turn_id: str, task: asyncio.Task[str | None]
    ) -> None:
        if self.runtime.task_cache.get(sid) is not task:
            return
        stopped = task.cancelled()
        failure = "已停止。" if stopped else task.result()
        metas = None
        refresh_error = ""
        previous = self.read(self.thread_list)
        if failure is None and not sid.startswith("draft:"):
            try:
                row = await asyncio.to_thread(get_thread, native_thread_id(sid))
                cached = self.runtime.message_cache.get(sid)
                if cached:
                    await asyncio.to_thread(sync_entry_ids, row, cached)
                metas = await asyncio.to_thread(self._read_thread_lists)
            except (ValueError, OSError, RuntimeError, SQLiteError) as exc:
                refresh_error = f"（会话列表更新失败：{exc}）"

        failure_html = ""
        async with reactive.lock():
            if self.runtime.task_cache.get(sid) is not task:
                return
            self.runtime.task_cache.pop(sid, None)
            if failure is not None:
                self.queued.pop(sid, None)
                failure_html = self.runtime.finalize_assistant(sid, failure, turn_id)
            self.runtime.settle_process(sid, turn_id)
            self.runtime.unmark_generating(sid)
            # 读取索引期间若其他交互已更新列表，不用旧快照覆盖。
            if metas is not None and self.read(self.thread_list) is previous:
                self._apply_thread_lists(*metas)
            title = self.runtime.thread_title(sid)
            status = (
                f"已停止：{title}" if stopped else failure or f"已完成：{title}{refresh_error}"
            )
            self.notify(
                status,
                kind="error" if (failure and not stopped) else ("warning" if stopped else "message"),
            )
            pending = self.queued.get(sid)
            if pending:
                text, attachments, prompt = pending.pop(0)
                if not pending:
                    self.queued.pop(sid, None)
                self._launch_turn(sid, text, attachments, prompt)
            self.touch_sidebar()
            await reactive.flush()

        if self._closed:
            return
        if sid in self.runtime.loaded_sessions and sid not in self.runtime.task_cache:
            await self.push_renderer(
                "process_patch",
                sid=sid,
                turn_id=turn_id,
                html_block=self.runtime.turn_process_html(sid, turn_id),
            )
            if failure_html:
                await self.push_renderer("finalize", sid=sid, html_block=failure_html)
        await self.push_compose_state()

    # ── 启动与懒加载同步 ──────────────────────────────────────────────────────

    async def sync_client(self) -> None:
        """客户端 DOM 与 custom handlers 就绪后同步目录、外观、输入栏及已激活会话。"""
        with contextlib.suppress(RuntimeError, ValueError):
            await self.push_model_catalog()
        with contextlib.suppress(RuntimeError, ValueError):
            await self.session.send_custom_message(
                "pr_workspace_appearance", {**appearance()}
            )
        with contextlib.suppress(RuntimeError, ValueError):
            await self.push_skill_catalog()
        with contextlib.suppress(RuntimeError, ValueError):
            await self.push_compose_state()
        sid = self.read(self.active_sid)
        if sid and sid in self.runtime.loaded_sessions:
            with contextlib.suppress(RuntimeError, ValueError):
                await self.push_renderer(
                    "hydrate", sid=sid, html_block=self.runtime.session_html(sid)
                )
                await self.push_renderer("switch", sid=sid)

    # 后台读取首屏列表，并在锁内刷新侧栏输出。
    async def boot(self) -> None:
        metas = None
        status = ""
        try:
            metas = await asyncio.to_thread(self._read_thread_lists)
        except (ValueError, OSError, RuntimeError, SQLiteError) as exc:
            status = f"读取会话失败：{exc}"
        hint = binary_problem()
        async with reactive.lock():
            if self._closed:
                return
            if self.read(self.threads_loading):
                if metas is not None:
                    items, archived = metas
                    self._apply_thread_lists(items, archived)
                else:
                    self.threads_loading.set(False)
                    if status:
                        self.notify(status, kind="error")
            if hint:
                self.notify(hint, kind="warning", duration=5)
            self.touch_sidebar()
            await reactive.flush()
        if not self._closed:
            await self.sync_client()
            # 首次加载且尚未选中会话时，自动恢复上次阅读/编辑的线程（或回退到最新未归档线程）并落到底部。
            if not self.read(self.active_sid):
                target_sid = self._pick_restore_thread()
                if target_sid:
                    await self.activate(target_sid)

    # 选择重载后默认打开的真实线程：优先 settings.json 记住的未归档线程，否则取最新更新的一条。
    def _pick_restore_thread(self) -> str:
        active_items = [
            meta for meta in self.read(self.thread_list)
            if meta.sid and not meta.sid.startswith("draft:")
        ]
        if not active_items:
            return ""
        remembered = ""
        with contextlib.suppress(OSError, ValueError):
            remembered = recent_thread()
        if remembered and any(meta.sid == remembered for meta in active_items):
            return remembered
        latest = max(active_items, key=lambda meta: _int(meta.updated_at))
        return latest.sid

    # 会话关闭后阻止后台任务继续提交 UI。
    def close(self) -> None:
        self._closed = True
        self.queued.clear()
        for task in list(self.runtime.task_cache.values()):
            if hasattr(task, "cancel") and not task.done():
                task.cancel()
        self.pool.close()
        self.runtime.close_all()

    @staticmethod
    def provider_sid(provider: str, native_id: str) -> str:
        return provider_sid(provider, native_id)
