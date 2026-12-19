"""事件层：会话、聊天与回合相关的事件登记。

只借一个入口：Workbench。这里不读写磁盘、不碰进程，也不直接改渲染。
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
from pathlib import Path
from sqlite3 import Error as SQLiteError
from typing import Any
from uuid import uuid4

from shiny import reactive, render, ui

from .agent import native_thread_id, provider_sid
from .config import remember
from .data import (
    IMAGE_TYPES,
    delete_thread,
    directory as thread_directory,
    export_json,
    export_markdown,
    file_for_safe,
    read_thread_messages,
    rollback_last_user_turn,
    search_messages,
    set_archived,
    store_uploads,
)
from .data import fork as fork_thread_data
from .data import get as get_thread
from .data import update as update_thread
from .icons import pr_icon
from .kernel import ATTACHMENTS
from .skills import (
    expand_skill_mentions,
    extract_skill_bindings,
    list_skills,
    read_skill_content,
    toggle_skill,
)
from .state import Workbench
from .transcript import ThreadMeta
from .ui import (
    build_attachment_preview,
    build_chat_title,
    build_sidebar,
    build_skill_doc_panel,
    build_skills_panel,
)
from .workspace import expand_references


def register(wb: Workbench) -> None:
    input, output, session = wb.input, wb.output, wb.session
    active_uploads: reactive.value[list[dict]] = reactive.value([])

    # ── 懒加载就绪握手 ────────────────────────────────────────────────────────

    @reactive.effect
    @reactive.event(input.pr_client_ready)
    async def client_ready() -> None:
        await wb.sync_client()

    # ── 会话创建与切换 ────────────────────────────────────────────────────────

    @reactive.effect
    @reactive.event(input.pr_new_thread)
    async def new_thread() -> None:
        payload = input.pr_new_thread()
        target = payload.get("cwd") if isinstance(payload, dict) else None
        try:
            await wb.create_thread(str(target) if target else None)
        except (ValueError, OSError) as exc:
            wb.notify(f"无法新建会话：{exc}")

    @reactive.effect
    @reactive.event(input.pr_thread_select)
    async def select_thread() -> None:
        sid = str(input.pr_thread_select() or "")
        if sid:
            await wb.activate(sid)

    @reactive.effect
    @reactive.event(input.pr_refresh_threads)
    async def refresh_thread_list() -> None:
        wb.refresh_threads()
        wb.touch_sidebar()

    # ── 侧栏折叠 ──────────────────────────────────────────────────────────────

    @reactive.effect
    @reactive.event(input.pr_toggle_project)
    def toggle_project() -> None:
        raw = str(input.pr_toggle_project() or "")
        if not raw or raw == "None":
            return
        current = set(wb.project_collapsed.get())
        current.symmetric_difference_update({raw})
        wb.project_collapsed.set(frozenset(current))

    @reactive.effect
    @reactive.event(input.pr_toggle_project_threads_more)
    def toggle_project_threads_more() -> None:
        wb.threads_expanded.set(not wb.threads_expanded.get())

    # ── 行内按钮：重命名 / 分叉 / 归档 ────────────────────────────────────────

    # 处理会话操作；归档时同时丢弃该会话的待发送队列。
    @reactive.effect
    @reactive.event(input.pr_thread_action)
    async def thread_action() -> None:
        payload = input.pr_thread_action() or {}
        sid = str(payload.get("sid") or "")
        action = str(payload.get("action") or "")
        if not sid or sid.startswith("draft:"):
            return
        if action == "unarchive":
            try:
                await asyncio.to_thread(set_archived, native_thread_id(sid), False)
                wb.refresh_threads()
                wb.notify("已恢复")
                await wb.activate(sid)
            except (ValueError, OSError) as exc:
                wb.notify(f"恢复失败：{exc}")
            wb.touch_sidebar()
        elif action == "archive":
            try:
                service = wb.pool.get(sid)
                if service is not None:
                    await wb.call(service, "archive_thread", sid)
                else:
                    update_thread(native_thread_id(sid), archived=1)
                wb.queued.pop(sid, None)
                wb.runtime.drop_session(sid)
                if wb.read(wb.active_sid) == sid:
                    wb.active_sid.set("")
                    wb.active_title.set("新会话")
                    await wb.push_renderer("switch", placeholder_text="请选择会话")
                wb.refresh_threads()
                wb.notify("已归档")
            except (ValueError, OSError, RuntimeError) as exc:
                wb.notify(f"归档失败：{exc}")
            wb.touch_sidebar()
        elif action == "fork":
            await fork(wb, sid)
        elif action in {"export", "export_json"}:
            await export(wb, sid, as_json=action == "export_json")
        elif action == "copy_path":
            try:
                row = get_thread(native_thread_id(sid))
                session_path = file_for_safe(row)
                if session_path is not None:
                    await session.send_custom_message(
                        "pr_copy_text", {"text": str(session_path.resolve())}
                    )
                    wb.notify("已复制会话路径")
                else:
                    folder = thread_directory(row)
                    await session.send_custom_message(
                        "pr_copy_text", {"text": str(folder.resolve())}
                    )
                    wb.notify("尚未生成存档文件，已复制会话目录")
            except (ValueError, OSError) as exc:
                wb.notify(f"复制会话路径失败：{exc}")
        elif action == "delete":
            try:
                if wb.runtime.is_generating(sid):
                    wb.notify("请先停止当前运行中的任务再删除")
                    return
                row = get_thread(native_thread_id(sid))
                wb.queued.pop(sid, None)
                wb.runtime.drop_session(sid)
                await asyncio.to_thread(delete_thread, row)
                if wb.read(wb.active_sid) == sid:
                    wb.active_sid.set("")
                    wb.active_title.set("新会话")
                    await wb.push_renderer("switch", placeholder_text="请选择会话")
                wb.refresh_threads()
                wb.notify("已移入回收站")
            except (ValueError, OSError, RuntimeError) as exc:
                wb.notify(f"删除失败：{exc}")
            wb.touch_sidebar()

    async def export(target: Workbench, sid: str, *, as_json: bool = False) -> None:
        try:
            row = get_thread(native_thread_id(sid))
            content = await asyncio.to_thread(
                export_json if as_json else export_markdown, row
            )
        except (ValueError, OSError) as exc:
            target.notify(f"导出失败：{exc}")
            return
        name = (
            "".join(c for c in row.title if c not in '/\\:*?"<>|').strip() or row.id[:8]
        )
        suffix = "json" if as_json else "md"
        filename = f"{name}.{suffix}"
        mime = "application/json" if as_json else "text/markdown"
        await session.send_custom_message(
            "pr_download",
            {"name": filename, "mime": mime + ";charset=utf-8", "content": content},
        )
        target.notify(f"已导出：{filename}")

    @reactive.effect
    @reactive.event(input.pr_thread_rename)
    async def thread_rename() -> None:
        payload = input.pr_thread_rename() or {}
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
            wb.notify(f"已重命名：{value}")
        except (ValueError, OSError, RuntimeError) as exc:
            wb.notify(f"重命名失败：{exc}")
        wb.touch_sidebar()

    async def fork(target: Workbench, sid: str = "") -> None:
        sid = sid or target.read(target.active_sid)
        if not sid or sid.startswith("draft:"):
            target.notify("请先打开一个有历史的会话")
            return
        if target.runtime.is_generating(sid):
            target.notify("请在当前回合结束后分叉")
            return
        try:
            source = get_thread(native_thread_id(sid))
            branch, _ = await asyncio.to_thread(fork_thread_data, source, None)
        except (ValueError, OSError) as exc:
            target.notify(f"分叉失败：{exc}")
            return
        target.refresh_threads()
        await target.activate(provider_sid("pi-rust", branch.id))
        target.notify("已从末尾创建分叉")

    @reactive.effect
    @reactive.event(input.pr_fork_thread)
    async def fork_thread() -> None:
        await fork(wb)

    @reactive.effect
    @reactive.event(input.pr_msg_fork)
    async def fork_from_message() -> None:
        payload = input.pr_msg_fork() or {}
        if not isinstance(payload, dict):
            return
        entry_id = str(payload.get("entry_id") or "").strip()
        sid = str(wb.read(wb.active_sid) or "")
        if not sid or sid.startswith("draft:") or not entry_id:
            wb.notify("请先打开一个有历史的会话")
            return
        if wb.runtime.is_generating(sid):
            wb.notify("请在当前回合结束后分叉")
            return
        try:
            source = await asyncio.to_thread(get_thread, native_thread_id(sid))
            branch, _ = await asyncio.to_thread(
                fork_thread_data, source, entry_id, through=True
            )
        except (ValueError, OSError) as exc:
            wb.notify(f"分叉失败：{exc}")
            return
        wb.refresh_threads()
        await wb.activate(provider_sid("pi-rust", branch.id))
        wb.notify("已从该消息创建分叉")

    @reactive.effect
    @reactive.event(input.pr_turn_rollback)
    async def rollback_user_turn() -> None:
        req = input.pr_turn_rollback() or {}
        entry_id = str(req.get("entry_id") or "").strip() if isinstance(req, dict) else ""
        sid = str(wb.read(wb.active_sid) or "")
        if not sid or sid.startswith("draft:"):
            wb.notify("当前会话尚无已存档回合")
            return
        if wb.runtime.is_generating(sid):
            wb.notify("请先停止当前生成的回合再回撤编辑")
            return
        try:
            service = wb.pool.get(sid)
            if service is not None:
                await service.disconnect()
                wb.pool.drop(sid)
            row = await asyncio.to_thread(get_thread, native_thread_id(sid))
            result = await asyncio.to_thread(rollback_last_user_turn, row, entry_id)
            collapsed_text, skill_bindings = extract_skill_bindings(
                str(result.get("text") or "")
            )

            restored_uploads: list[dict[str, Any]] = []
            mime_to_ext = {mime: ext for ext, mime in IMAGE_TYPES.items()}
            rollback_dir = ATTACHMENTS / "_rollback"
            for img in result.get("images") or []:
                if not isinstance(img, dict):
                    continue
                b64 = str(img.get("data") or "").strip()
                mime = str(img.get("mime") or "image/png").split(";")[0].strip().lower()
                ext = mime_to_ext.get(mime, ".png")
                if not b64:
                    continue
                raw_bytes = base64.b64decode(b64)
                rollback_dir.mkdir(parents=True, exist_ok=True)
                target_img = rollback_dir / f"{uuid4().hex}{ext}"
                target_img.write_bytes(raw_bytes)
                name = str(img.get("name") or f"image{ext}")
                if not Path(name).suffix:
                    name = f"{name}{ext}"
                restored_uploads.append(
                    {"name": name, "type": mime, "datapath": str(target_img)}
                )

            for ref in result.get("files") or []:
                if not isinstance(ref, dict):
                    continue
                fpath = Path(str(ref.get("path") or ""))
                if not fpath.is_file():
                    continue
                restored_uploads.append(
                    {
                        "name": str(ref.get("name") or fpath.name),
                        "type": "application/octet-stream",
                        "datapath": str(fpath),
                    }
                )

            active_uploads.set(restored_uploads)
            if not restored_uploads:
                await session.send_custom_message(
                    "pr_clear_attachments", {"input_id": "pr_chat_attachments"}
                )

            updated_row = await asyncio.to_thread(get_thread, native_thread_id(sid))
            messages = await asyncio.to_thread(read_thread_messages, updated_row)
            html_block = wb.runtime.load_history(sid, messages)
            await wb.push_renderer("hydrate", sid=sid, html_block=html_block)
            wb.refresh_threads()
            wb.touch_sidebar()
            await wb.push_compose_state()
            await session.send_custom_message(
                "pr_composer_restore",
                {"text": collapsed_text, "skills": skill_bindings},
            )
            wb.notify("已回撤最后一条消息到输入框")
        except (ValueError, OSError, RuntimeError, SQLiteError) as exc:
            wb.notify(f"回撤失败：{exc}")

    # ── 模型与思考等级 ────────────────────────────────────────────────────────

    # 未启动的会话只保存选择，不因切换控件值而启动运行器。
    async def save_inactive_control(sid: str, field: str, value: str) -> None:
        if sid.startswith("draft:"):
            return
        row = await asyncio.to_thread(get_thread, native_thread_id(sid))
        if getattr(row, field) != value:
            await asyncio.to_thread(update_thread, row.id, **{field: value})

    # 模型未变化时跳过 RPC，例如从侧栏打开正在生成的会话。
    @reactive.effect
    @reactive.event(input.pr_model)
    async def change_model() -> None:
        value = str(input.pr_model() or "")
        sid = wb.read(wb.active_sid)
        if not value or not sid:
            return
        service = wb.pool.get(sid)
        try:
            if service is None:
                await save_inactive_control(sid, "model", value)
                remember(value, str(input.pr_effort() or ""))
                return
            if service.thread is not None and service.thread.model == value:
                return
            await wb.call(service, "set_model", value)
            wb.notify(f"已切换模型：{value}")
        except (ValueError, OSError, RuntimeError, SQLiteError) as exc:
            wb.notify(f"切换模型失败：{exc}")

    # 未变化的思考等级也跳过 RPC，未启动时只写会话配置。
    @reactive.effect
    @reactive.event(input.pr_effort)
    async def change_effort() -> None:
        value = str(input.pr_effort() or "")
        sid = wb.read(wb.active_sid)
        if not value or not sid:
            return
        service = wb.pool.get(sid)
        try:
            if service is None:
                await save_inactive_control(sid, "thinking", value)
                remember(str(input.pr_model() or ""), value)
                return
            if service.thread is not None and service.thread.thinking == value:
                return
            await wb.call(service, "set_thinking", value)
            wb.notify(f"已切换思考等级：{value}")
        except (ValueError, OSError, RuntimeError, SQLiteError) as exc:
            wb.notify(f"切换思考等级失败：{exc}")

    # ── 发送、附件与等待队列 ───────────────────────────────────────────────────

    @reactive.effect
    @reactive.event(input.pr_chat_attachments)
    def sync_chat_attachments() -> None:
        items = list(input.pr_chat_attachments() or [])
        if items:
            active_uploads.set(items)

    @reactive.effect
    @reactive.event(input.pr_attachment_remove)
    async def remove_chat_attachment() -> None:
        raw_idx = input.pr_attachment_remove()
        current = list(active_uploads.get() or [])
        if not current:
            return
        if str(raw_idx) == "all":
            remaining: list[dict] = []
        else:
            try:
                idx = int(str(raw_idx))
            except ValueError:
                return
            remaining = [item for i, item in enumerate(current) if i != idx]
        active_uploads.set(remaining)
        if not remaining:
            await session.send_custom_message(
                "pr_clear_attachments", {"input_id": "pr_chat_attachments"}
            )

    @reactive.effect
    @reactive.event(input.pr_img_copied)
    def notify_image_copied() -> None:
        info = input.pr_img_copied()
        if isinstance(info, dict) and info.get("ok"):
            wb.notify("已复制图片到剪贴板", duration=2.4)
        else:
            reason = str(info.get("reason") or "").strip() if isinstance(info, dict) else ""
            wb.notify(
                f"复制图片失败：{reason}" if reason else "当前浏览器环境不支持写入图片剪贴板",
                type="warning",
                duration=3.5,
            )

    @reactive.effect
    @reactive.event(input.pr_queue_remove)
    async def remove_queued_message() -> None:
        sid = wb.read(wb.active_sid)
        if not sid:
            return
        raw_idx = input.pr_queue_remove()
        queue_list = wb.queued.get(sid)
        if not queue_list:
            return
        if str(raw_idx) == "all":
            wb.queued.pop(sid, None)
        else:
            try:
                idx = int(str(raw_idx))
            except ValueError:
                return
            if 0 <= idx < len(queue_list):
                queue_list.pop(idx)
            if not queue_list:
                wb.queued.pop(sid, None)
        await wb.push_compose_state()

    @reactive.effect
    @reactive.event(input.pr_chat_submit)
    async def submit_chat_draft() -> None:
        payload = input.pr_chat_submit()
        if not isinstance(payload, dict):
            return
        text = str(payload.get("text") or "").strip()
        bindings = payload.get("bindings") if isinstance(payload.get("bindings"), dict) else {}
        uploads = list(active_uploads.get() or [])
        if not text and not uploads:
            return
        sid = wb.read(wb.active_sid)

        if not uploads and text == "/new":
            await session.send_custom_message(
                "pr_submitted", {"sequence": payload.get("sequence")}
            )
            try:
                await wb.create_thread()
            except (ValueError, OSError) as exc:
                wb.notify(f"无法新建会话：{exc}")
            return

        if not uploads and text == "/fork":
            await session.send_custom_message(
                "pr_submitted", {"sequence": payload.get("sequence")}
            )
            await fork(wb, sid)
            return

        if not uploads and (text == "/compact" or text.startswith("/compact ")):
            if not sid or sid.startswith("draft:"):
                wb.notify("请先发送至少一轮对话后再压缩上下文")
                return
            if wb.runtime.is_generating(sid):
                wb.notify("请在当前回合结束后再压缩上下文")
                return
            await session.send_custom_message(
                "pr_submitted", {"sequence": payload.get("sequence")}
            )
            wb.notify("正在压缩上下文…")
            try:
                service = wb.service(sid)
                instructions = text[len("/compact") :].strip()
                await service.compact(instructions)
                row = await asyncio.to_thread(get_thread, native_thread_id(sid))
                messages = await asyncio.to_thread(read_thread_messages, row)
                html_block = wb.runtime.load_history(sid, messages)
                await wb.push_renderer("hydrate", sid=sid, html_block=html_block)
                await wb.push_compose_state()
                wb.notify("上下文压缩完成")
            except (ValueError, OSError, RuntimeError, SQLiteError) as error:
                wb.notify(f"压缩失败：{error}")
            return

        if not sid:
            try:
                sid = await wb.create_thread()
            except (ValueError, OSError) as exc:
                wb.notify(f"无法新建会话：{exc}")
                return
        queue = wb.runtime.is_generating(sid)
        if queue and len(wb.queued.get(sid, [])) >= 5:
            wb.notify("最多排队五条消息")
            return
        try:
            if sid.startswith("draft:"):
                sid = await wb.promote_draft(sid)
            cwd = str(wb.read(wb.project_cwd) or "")
            display_text = await asyncio.to_thread(
                expand_skill_mentions, text, bindings, cwd
            )
            prompt = await asyncio.to_thread(expand_references, display_text)
            attachments = await asyncio.to_thread(
                store_uploads,
                native_thread_id(sid),
                uploads,
            )
            if queue and wb.runtime.is_generating(sid):
                wb.queued.setdefault(sid, []).append((display_text, attachments, prompt))
                await wb.push_compose_state()
            else:
                await wb.start_turn(sid, display_text, attachments, prompt=prompt)
        except (ValueError, OSError, RuntimeError) as error:
            wb.notify(f"发送失败：{error}")
            return
        active_uploads.set([])
        await session.send_custom_message(
            "pr_submitted", {"sequence": payload.get("sequence")}
        )
        await session.send_custom_message(
            "pr_clear_attachments", {"input_id": "pr_chat_attachments"}
        )

    # 停止本次捕获的回合，并清空其排队消息。
    @reactive.effect
    @reactive.event(input.pr_chat_stop)
    async def stop_chat_turn() -> None:
        sid = wb.read(wb.active_sid)
        if not sid:
            return
        wb.queued.pop(sid, None)
        await wb.push_compose_state()
        task = wb.runtime.task_cache.get(sid)
        if task is None or task.done():
            return
        service = wb.pool.get(sid)
        if service is not None:
            with contextlib.suppress(ValueError, OSError, RuntimeError):
                await wb.call(service, "interrupt")
        if not task.done():
            task.cancel()

    # ── 正文检索（按侧栏版本与关键词缓存，归档/恢复后重查） ──────────────────

    cache: dict[tuple[int, str], list[dict]] = {}

    # 只缓存当前列表版本的未归档命中，避免已归档会话留在结果里。
    def search_hits(keyword: str, revision: int) -> list[dict]:
        key = (revision, keyword)
        if key in cache:
            return cache[key]
        try:
            found = search_messages(keyword, limit=24)
        except (ValueError, OSError):
            found = []
        mapped = [
            {**hit, "sid": provider_sid("pi-rust", str(hit.get("id") or ""))}
            for hit in found
        ]
        if len(cache) >= 8:
            cache.pop(next(iter(cache)))
        cache[key] = mapped
        return mapped

    # ── 输出 ──────────────────────────────────────────────────────────────────

    @reactive.effect
    @reactive.event(input.pr_search_jump)
    async def jump_to_match() -> None:
        hit = input.pr_search_jump()
        if not isinstance(hit, dict) or not hit.get("sid"):
            return
        sid = str(hit["sid"])
        if not wb.runtime.is_generating(sid):
            wb.runtime.loaded_sessions.discard(sid)
        await wb.activate(sid)
        await session.send_custom_message(
            "pr_jump", {"entry": str(hit.get("entry") or "")}
        )

    @output
    @render.ui
    def pr_chat_title() -> Any:
        return build_chat_title(wb.active_title.get())

    # 始终读取顶部搜索框过滤未归档会话，命中至少 2 字时追加正文检索。
    @output
    @render.ui
    def pr_sidebar_threads() -> Any:
        revision = wb.sidebar_revision.get()
        keyword = wb.input_value("pr_thread_search").strip().lower()
        return build_sidebar(
            threads=wb.thread_list.get(),
            archived=[] if keyword else wb.archived_list.get(),
            projects=wb.projects(),
            active_sid=wb.active_sid.get(),
            runtime=wb.runtime,
            keyword=keyword,
            collapsed=wb.project_collapsed.get(),
            expanded=wb.threads_expanded.get(),
            loading=bool(wb.threads_loading.get()),
            hits=search_hits(keyword, revision) if len(keyword) >= 2 else None,
        )

    @output(suspend_when_hidden=False)
    @render.ui
    def pr_attachment_preview() -> Any:
        return build_attachment_preview(active_uploads.get() or [])

    # ── 技能面板、临时重命名注销与文档查看 ─────────────────────────────────────

    @reactive.effect
    @reactive.event(input.pr_skills_toggle)
    def toggle_skills_panel() -> None:
        wb.skills_open.set(not wb.read(wb.skills_open))

    @reactive.effect
    @reactive.event(input.pr_skills_filter)
    def change_skills_filter() -> None:
        val = str(input.pr_skills_filter() or "all")
        if val in {"all", "global", "project"}:
            wb.skills_filter.set(val)

    @reactive.effect
    @reactive.event(input.pr_skills_refresh)
    async def refresh_skills_panel() -> None:
        sid = str(wb.read(wb.active_sid) or "")
        service = wb.pool.get(sid)
        if service is not None and not service.busy:
            with contextlib.suppress(RuntimeError, OSError, ValueError):
                await service.reload_commands()
        wb.touch_skills()
        with contextlib.suppress(RuntimeError, ValueError):
            await wb.push_skill_catalog()
        wb.notify("已刷新技能清单")

    @reactive.effect
    @reactive.event(input.pr_skill_toggle)
    async def handle_skill_toggle() -> None:
        payload = input.pr_skill_toggle()
        if not isinstance(payload, dict):
            return
        path_str = str(payload.get("path") or "").strip()
        enable = bool(payload.get("enable"))
        cwd = str(wb.read(wb.project_cwd) or "")
        try:
            updated = await asyncio.to_thread(toggle_skill, path_str, enable, cwd)
            sid = str(wb.read(wb.active_sid) or "")
            service = wb.pool.get(sid)
            if service is not None and not service.busy:
                with contextlib.suppress(RuntimeError, OSError, ValueError):
                    await service.reload_commands()
            wb.touch_skills()
            with contextlib.suppress(RuntimeError, ValueError):
                await wb.push_skill_catalog()
            wb.notify(
                f"已{'恢复启用' if updated.enabled else '临时注销'}技能：{updated.name}"
            )
        except (ValueError, OSError) as exc:
            wb.notify(f"操作技能失败：{exc}")

    @reactive.effect
    @reactive.event(input.pr_skill_insert)
    async def insert_skill_token() -> None:
        payload = input.pr_skill_insert()
        if not isinstance(payload, dict):
            return
        name = str(payload.get("name") or "").strip()
        path = str(payload.get("path") or "").strip()
        if not name:
            return
        wb.skill_doc.set(None)
        await session.send_custom_message(
            "pr_composer_insert_skill", {"name": name, "path": path}
        )

    @reactive.effect
    @reactive.event(input.pr_skill_open)
    async def open_skill_doc() -> None:
        payload = input.pr_skill_open()
        if not isinstance(payload, dict):
            return
        path = str(payload.get("path") or "").strip()
        fallback_name = str(payload.get("name") or "").strip()
        cwd = str(wb.read(wb.project_cwd) or "")
        try:
            entry, content = await asyncio.to_thread(read_skill_content, path, cwd)
            wb.skill_doc.set(
                {
                    "name": entry.name if entry else (fallback_name or Path(path).parent.name),
                    "path": entry.path if entry else path,
                    "source_label": entry.source_label if entry else "技能",
                    "enabled": entry.enabled if entry else True,
                    "content": content,
                }
            )
        except (ValueError, OSError) as exc:
            wb.notify(f"无法读取技能文档：{exc}")

    @reactive.effect
    @reactive.event(input.pr_skill_doc_close)
    def close_skill_doc() -> None:
        wb.skill_doc.set(None)

    @output
    @render.ui
    def pr_skills_head_btn() -> Any:
        wb.skills_revision.get()
        is_open = bool(wb.skills_open.get())
        cwd = str(wb.project_cwd.get() or "")
        skills = list_skills(cwd)
        enabled_count = sum(1 for item in skills if item.enabled)
        return ui.tags.button(
            pr_icon("lightning-charge"),
            ui.span("技能", class_="chat-head-action-label"),
            ui.span(str(enabled_count), class_="chat-head-badge"),
            id="pr_toggle_skills_btn",
            type="button",
            class_="chat-head-action" + (" is-active" if is_open else ""),
            title="管理与预览技能（临时重命名注销/恢复、查看 SKILL.md）",
            aria_label="技能管理",
            aria_expanded="true" if is_open else "false",
            onclick="Shiny.setInputValue('pr_skills_toggle', Math.random(), {priority: 'event'})",
        )

    @output(suspend_when_hidden=False)
    @render.ui
    def pr_skills_panel() -> Any:
        wb.skills_revision.get()
        is_open = bool(wb.skills_open.get())
        source_filter = str(wb.skills_filter.get() or "all")
        keyword = wb.input_value("pr_skills_search")
        cwd = str(wb.project_cwd.get() or "")
        skills = list_skills(cwd)
        return build_skills_panel(
            open=is_open,
            skills=skills,
            keyword=keyword,
            source_filter=source_filter,
        )

    @output
    @render.ui
    def pr_skill_doc_panel() -> Any:
        return build_skill_doc_panel(wb.skill_doc.get())
