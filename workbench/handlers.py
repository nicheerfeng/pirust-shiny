"""事件层：会话、聊天与回合相关的事件登记。

只借一个入口：Workbench。这里不读写磁盘、不碰进程，也不直接改渲染。
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any

from shiny import reactive, render, ui

from .agent import native_thread_id, provider_sid
from .config import remember
from .data import delete_thread
from .data import export_json, export_markdown
from .data import fork as fork_thread_data
from .data import get as get_thread
from .data import search_messages
from .data import store_uploads
from .data import update as update_thread
from .state import Workbench
from .transcript import ThreadMeta
from .ui import (
    build_attachment_preview,
    build_chat_title,
    build_search_panel,
    build_sidebar,
)
from .workspace import expand_references


def register(wb: Workbench) -> None:
    input, output, session = wb.input, wb.output, wb.session

    # ── 会话创建与切换 ────────────────────────────────────────────────────────

    @reactive.effect
    @reactive.event(input.new_thread)
    async def new_thread() -> None:
        payload = input.new_thread()
        target = payload.get("cwd") if isinstance(payload, dict) else None
        await wb.create_thread(str(target) if target else None)

    @reactive.effect
    @reactive.event(input.thread_select)
    async def select_thread() -> None:
        sid = str(input.thread_select() or "")
        if sid:
            await wb.activate(sid)

    @reactive.effect
    @reactive.event(input.refresh_threads)
    async def refresh_thread_list() -> None:
        wb.refresh_threads()
        wb.touch_sidebar()

    # ── 侧栏折叠与搜索 ────────────────────────────────────────────────────────

    @reactive.effect
    @reactive.event(input.toggle_search)
    def toggle_search() -> None:
        wb.search_open.set(not wb.search_open.get())

    @reactive.effect
    @reactive.event(input.toggle_project)
    def toggle_project() -> None:
        raw = str(input.toggle_project() or "")
        if not raw or raw == "None":
            return
        current = set(wb.project_collapsed.get())
        current.symmetric_difference_update({raw})
        wb.project_collapsed.set(frozenset(current))

    @reactive.effect
    @reactive.event(input.toggle_project_threads_more)
    def toggle_project_threads_more() -> None:
        wb.threads_expanded.set(not wb.threads_expanded.get())

    # ── 行内按钮：重命名 / 分叉 / 归档 ────────────────────────────────────────

    @reactive.effect
    @reactive.event(input.thread_action)
    async def thread_action() -> None:
        payload = input.thread_action() or {}
        sid = str(payload.get("sid") or "")
        action = str(payload.get("action") or "")
        if not sid or sid.startswith("draft:"):
            return
        if action == "archive":
            try:
                service = wb.pool.get(sid)
                if service is not None:
                    await wb.call(service, "archive_thread", sid)
                else:
                    update_thread(native_thread_id(sid), archived=1)
                wb.runtime.drop_session(sid)
                if wb.read(wb.active_sid) == sid:
                    wb.active_sid.set("")
                    wb.active_title.set("新会话")
                    await wb.push_renderer("switch", placeholder_text="请选择会话")
                wb.refresh_threads()
                wb.list_status.set("已归档")
            except (ValueError, OSError, RuntimeError) as exc:
                wb.list_status.set(f"归档失败：{exc}")
            wb.touch_sidebar()
        elif action == "fork":
            await fork(wb, sid)
        elif action in {"export", "export_json"}:
            await export(wb, sid, as_json=action == "export_json")
        elif action == "delete":
            wb.delete_pending.set(sid)
            ui.modal_show(
                ui.modal(
                    ui.p(f"删除会话「{wb.runtime.thread_title(sid, '该会话')}」？"),
                    ui.p(
                        "会话目录会移入回收站，可还原；索引条目会被移除。",
                        class_="settings-block-desc",
                    ),
                    title="删除会话",
                    easy_close=True,
                    footer=ui.div(
                        ui.modal_button("取消"),
                        ui.input_action_button(
                            "thread_delete_yes", "删除", class_="btn-danger"
                        ),
                    ),
                ),
                session=session,
            )

    @reactive.effect
    @reactive.event(input.thread_delete_yes)
    async def thread_delete_yes() -> None:
        sid = wb.delete_pending.get()
        wb.delete_pending.set("")
        if not sid:
            return
        try:
            if wb.runtime.is_generating(sid):
                raise ValueError("请先停止该会话的运行")
            row = get_thread(native_thread_id(sid))
            service = wb.pool.get(sid)
            if service is not None:
                await service.disconnect()
                wb.pool.drop(sid)
            await asyncio.to_thread(delete_thread, row)
        except (ValueError, OSError, RuntimeError) as exc:
            wb.list_status.set(f"删除失败：{exc}")
            return
        finally:
            ui.modal_remove()
        wb.runtime.drop_session(sid)
        if wb.read(wb.active_sid) == sid:
            wb.active_sid.set("")
            wb.active_title.set("新会话")
            await wb.push_renderer("switch", placeholder_text="请选择会话")
        wb.refresh_threads()
        wb.list_status.set("已删除，目录在回收站")
        wb.touch_sidebar()

    async def export(target: Workbench, sid: str, *, as_json: bool = False) -> None:
        try:
            row = get_thread(native_thread_id(sid))
            content = await asyncio.to_thread(
                export_json if as_json else export_markdown, row
            )
        except (ValueError, OSError) as exc:
            target.list_status.set(f"导出失败：{exc}")
            return
        name = (
            "".join(c for c in row.title if c not in '/\\:*?"<>|').strip() or row.id[:8]
        )
        suffix = "json" if as_json else "md"
        filename = f"{name}.{suffix}"
        mime = "application/json" if as_json else "text/markdown"
        await session.send_custom_message(
            "nb_download",
            {"name": filename, "mime": mime + ";charset=utf-8", "content": content},
        )
        target.list_status.set(f"已导出：{filename}")

    @reactive.effect
    @reactive.event(input.thread_rename)
    async def thread_rename() -> None:
        payload = input.thread_rename() or {}
        sid = str(payload.get("sid") or "")
        value = " ".join(str(payload.get("value") or "").split())[:100]
        if not sid or not value or sid.startswith("draft:"):
            return
        try:
            service = wb.pool.get(sid)
            if service is not None:
                await wb.call(service, "rename_thread", sid, value)
            else:
                update_thread(native_thread_id(sid), title=value)
            meta = wb.runtime.thread_meta.get(sid)
            if meta is not None:
                wb.runtime.set_meta(
                    ThreadMeta(
                        sid,
                        value,
                        cwd=meta.cwd,
                        source=meta.source,
                        updated_at=meta.updated_at,
                        provider=meta.provider,
                    )
                )
            if wb.read(wb.active_sid) == sid:
                wb.active_title.set(value)
            wb.refresh_threads()
            wb.list_status.set(f"已重命名：{value}")
        except (ValueError, OSError, RuntimeError) as exc:
            wb.list_status.set(f"重命名失败：{exc}")
        wb.touch_sidebar()

    async def fork(target: Workbench, sid: str = "") -> None:
        sid = sid or target.read(target.active_sid)
        if not sid or sid.startswith("draft:"):
            target.list_status.set("请先打开一个有历史的会话")
            return
        if target.runtime.is_generating(sid):
            target.list_status.set("请在当前回合结束后分叉")
            return
        try:
            source = get_thread(native_thread_id(sid))
            branch, _ = await asyncio.to_thread(fork_thread_data, source, None)
        except (ValueError, OSError) as exc:
            target.list_status.set(f"分叉失败：{exc}")
            return
        target.refresh_threads()
        await target.activate(provider_sid("pi-rust", branch.id))
        target.list_status.set("已从末尾创建分叉")

    @reactive.effect
    @reactive.event(input.fork_thread)
    async def fork_thread() -> None:
        await fork(wb)

    # ── 模型与思考等级 ────────────────────────────────────────────────────────

    @reactive.effect
    @reactive.event(input.model)
    async def change_model() -> None:
        value = str(input.model() or "")
        sid = wb.read(wb.active_sid)
        if not value or not sid:
            return
        service = wb.pool.get(sid)
        try:
            if service is None:
                remember(value, str(input.effort() or ""))
                return
            await wb.call(service, "set_model", value)
            wb.list_status.set(f"已切换模型：{value}")
        except (ValueError, OSError, RuntimeError) as exc:
            wb.list_status.set(f"切换模型失败：{exc}")

    @reactive.effect
    @reactive.event(input.effort)
    async def change_effort() -> None:
        value = str(input.effort() or "")
        sid = wb.read(wb.active_sid)
        if not value or not sid:
            return
        service = wb.pool.get(sid)
        try:
            if service is None:
                remember(str(input.model() or ""), value)
                return
            await wb.call(service, "set_thinking", value)
            wb.list_status.set(f"已切换思考等级：{value}")
        except (ValueError, OSError, RuntimeError) as exc:
            wb.list_status.set(f"切换思考等级失败：{exc}")

    # ── 发送与停止 ────────────────────────────────────────────────────────────

    @reactive.effect
    @reactive.event(input.chat_submit)
    async def submit_chat_draft() -> None:
        payload = input.chat_submit()
        if not isinstance(payload, dict):
            return
        text = str(payload.get("text") or "").strip()
        uploads = input.chat_attachments() or []
        if not text and not uploads:
            return
        sid = wb.read(wb.active_sid)
        if not sid:
            sid = await wb.create_thread()
        queue = wb.runtime.is_generating(sid)
        if queue and len(wb.queued.get(sid, [])) >= 5:
            wb.list_status.set("最多排队五条消息")
            return
        try:
            prompt = await asyncio.to_thread(expand_references, text)
            attachments = await asyncio.to_thread(
                store_uploads,
                sid if sid.startswith("draft:") else native_thread_id(sid),
                uploads,
            )
            if queue and wb.runtime.is_generating(sid):
                wb.queued.setdefault(sid, []).append((text, attachments, prompt))
                await wb.push_compose_state()
            else:
                await wb.start_turn(sid, text, attachments, prompt=prompt)
        except (ValueError, OSError, RuntimeError) as error:
            wb.list_status.set(f"发送失败：{error}")
            return
        await session.send_custom_message(
            "workbench_submitted", {"sequence": payload.get("sequence")}
        )
        await session.send_custom_message(
            "nb_clear_attachments", {"input_id": "chat_attachments"}
        )

    @reactive.effect
    @reactive.event(input.chat_stop)
    async def stop_chat_turn() -> None:
        sid = wb.read(wb.active_sid)
        if not sid:
            return
        wb.queued.pop(sid, None)
        service = wb.pool.get(sid)
        if service is not None:
            with contextlib.suppress(ValueError, OSError, RuntimeError):
                await wb.call(service, "interrupt")
        task = wb.runtime.task_cache.get(sid)
        if task is not None and not task.done():
            task.cancel()

    # ── 正文检索（按关键词缓存，避免每次按键都扫盘） ──────────────────────────

    cache: dict[str, list[dict]] = {}

    def search_hits(target: Workbench, keyword: str) -> list[dict]:
        if keyword in cache:
            return cache[keyword]
        try:
            found = search_messages(keyword, limit=24)
        except (ValueError, OSError):
            found = []
        mapped = [
            {**hit, "sid": provider_sid("pi-rust", str(hit.get("id") or ""))}
            for hit in found
        ]
        if len(cache) > 8:
            cache.pop(next(iter(cache)))
        cache[keyword] = mapped
        return mapped

    # ── 输出 ──────────────────────────────────────────────────────────────────

    @reactive.effect
    @reactive.event(input.search_jump)
    async def jump_to_match() -> None:
        hit = input.search_jump()
        if not isinstance(hit, dict) or not hit.get("sid"):
            return
        sid = str(hit["sid"])
        if not wb.runtime.is_generating(sid):
            wb.runtime.loaded_sessions.discard(sid)
        await wb.activate(sid)
        await session.send_custom_message(
            "workbench_jump", {"entry": str(hit.get("entry") or "")}
        )

    @output
    @render.ui
    def chat_title() -> Any:
        return build_chat_title(wb.active_title.get())

    @output
    @render.ui
    def search_panel() -> Any:
        return build_search_panel(open=wb.search_open.get())

    @output
    @render.ui
    def sidebar_threads() -> Any:
        wb.sidebar_revision.get()
        keyword = ""
        hits: list[dict] = []
        if wb.search_open.get():
            keyword = str(input.thread_search() or "").strip().lower()
            if len(keyword) >= 2:
                hits = search_hits(wb, keyword)
        return build_sidebar(
            threads=wb.thread_list.get(),
            archived=wb.archived_list.get(),
            projects=wb.projects(),
            active_sid=wb.active_sid.get(),
            runtime=wb.runtime,
            keyword=keyword,
            collapsed=wb.project_collapsed.get(),
            expanded=wb.threads_expanded.get(),
            loading=bool(wb.threads_loading.get()),
            hits=hits,
        )

    @output
    @render.ui
    def sidebar_status() -> Any:
        return ui.div(wb.list_status.get(), class_="sidebar-status")

    @output
    @render.ui
    def attachment_preview() -> Any:
        return build_attachment_preview(input.chat_attachments() or [])
