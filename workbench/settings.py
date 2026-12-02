"""设置层：运行器、模型服务商、项目挂载与系统目录选择器。

和事件层一样只借 Workbench 一个入口；设置面板的 HTML 由 ui.build_settings 生成。
"""

from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
from typing import Any

from shiny import reactive, render, ui

from .config import (
    BINARY,
    add_project,
    binary_problem,
    delete_provider,
    describe_platform,
    discover_runners,
    project_paths,
    providers,
    remove_project,
    runner_choice,
    save_cwd,
    save_provider as write_provider,
    save_runner_choice,
)
from .kernel import (
    browse_start,
    create_directory,
    list_directories,
    parent_of,
    windows_drives,
)
from .state import Workbench
from .ui import build_picker_panel, build_settings


def register_settings(wb: Workbench) -> None:
    input, output, session = wb.input, wb.output, wb.session

    # ── 打开与关闭 ────────────────────────────────────────────────────────────

    @reactive.effect
    @reactive.event(input.toggle_settings)
    def toggle_settings() -> None:
        wb.settings_open.set(not wb.settings_open.get())
        wb.settings_status.set("")

    @reactive.effect
    @reactive.event(input.cancel_settings)
    def cancel_settings() -> None:
        wb.settings_open.set(False)
        wb.settings_status.set("")

    @reactive.effect
    @reactive.event(input.save_defaults)
    async def save_settings() -> None:
        try:
            cwd = str(input.settings_cwd() or "").strip()
            if not cwd or not Path(cwd).is_dir():
                raise ValueError("请填写存在的工作目录")
            save_cwd(cwd)
            save_runner_choice(str(input.settings_runner() or ""))
            wb.project_cwd.set(str(Path(cwd)))
            wb.settings_status.set(binary_problem() or "已保存")
            wb.refresh_threads()
            wb.touch_sidebar()
        except (ValueError, OSError) as exc:
            wb.settings_status.set(f"保存失败：{exc}")

    # ── 服务商 ────────────────────────────────────────────────────────────────

    @reactive.effect
    @reactive.event(input.provider_new)
    def provider_new() -> None:
        wb.provider_selected.set("")
        wb.provider_mode.set("create")

    @reactive.effect
    @reactive.event(input.provider_edit_open)
    def provider_edit_open() -> None:
        if wb.provider_selected.get():
            wb.provider_mode.set("edit")

    @reactive.effect
    @reactive.event(input.provider_cancel)
    def provider_cancel() -> None:
        wb.provider_mode.set("browse")

    @reactive.effect
    @reactive.event(input.provider_action)
    async def provider_action() -> None:
        payload = input.provider_action() or {}
        name = str(payload.get("name") or "")
        action = str(payload.get("action") or "")
        if not name:
            return
        if action == "edit":
            wb.provider_selected.set(name)
            wb.provider_mode.set("edit")
        elif action == "copy":
            url = str((providers().get(name) or {}).get("baseUrl") or "")
            await session.send_custom_message("nb_copy_text", {"text": url})
        elif action == "delete":
            wb.provider_pending.set(name)
            ui.modal_show(
                ui.modal(
                    ui.p(f"删除服务商「{name}」？"),
                    ui.p(
                        "只移除配置，不影响已有会话与存档。",
                        class_="settings-block-desc",
                    ),
                    title="删除服务商",
                    easy_close=True,
                    footer=ui.div(
                        ui.modal_button("取消"),
                        ui.input_action_button(
                            "provider_delete_yes", "删除", class_="btn-danger"
                        ),
                    ),
                ),
                session=session,
            )

    @reactive.effect
    @reactive.event(input.provider_delete_yes)
    async def provider_delete_yes() -> None:
        name = wb.provider_pending.get()
        if not name:
            return
        try:
            delete_provider(name)
            wb.provider_pending.set("")
            wb.provider_selected.set("")
            wb.provider_mode.set("browse")
            ui.modal_remove()
            await wb.push_model_catalog()
            wb.settings_status.set(f"已删除服务商：{name}")
        except (ValueError, OSError) as exc:
            wb.settings_status.set(f"删除失败：{exc}")

    @reactive.effect
    @reactive.event(input.save_provider)
    async def save_provider() -> None:
        try:
            name = str(input.provider_id() or "").strip()
            definitions = json.loads(str(input.provider_models() or "[]"))
            write_provider(
                name,
                {
                    "api": str(input.provider_api() or "openai-completions"),
                    "baseUrl": str(input.provider_url() or ""),
                    "models": definitions,
                },
                str(input.provider_key() or ""),
            )
            wb.provider_selected.set(name)
            wb.provider_mode.set("browse")
            await wb.push_model_catalog()
            wb.settings_status.set("模型资源已保存，新会话生效")
        except (ValueError, OSError) as exc:
            wb.settings_status.set(f"保存失败：{exc}")

    @reactive.effect
    @reactive.event(input.provider_edit)
    def track_provider() -> None:
        # 设置面板本身不读 provider_edit（会形成循环依赖），由这里中转
        wb.provider_selected.set(str(input.provider_edit() or ""))

    @reactive.effect
    @reactive.event(input.provider_edit)
    def edit_provider() -> None:
        name = str(input.provider_edit() or "")
        provider = providers().get(name, {})
        ui.update_text("provider_id", value=name, session=session)
        ui.update_text(
            "provider_url", value=str(provider.get("baseUrl") or ""), session=session
        )
        ui.update_select(
            "provider_api",
            selected=str(provider.get("api") or "openai-completions"),
            session=session,
        )
        ui.update_text_area(
            "provider_models",
            value=json.dumps(
                provider.get("models") or [{"id": "模型标识"}],
                ensure_ascii=False,
                indent=2,
            ),
            session=session,
        )

    @reactive.effect
    @reactive.event(input.model_catalog_request)
    async def model_catalog_request() -> None:
        with contextlib.suppress(RuntimeError, ValueError):
            await wb.push_model_catalog()

    # ── 项目 ──────────────────────────────────────────────────────────────────

    @reactive.effect
    @reactive.event(input.project_add_yes)
    def project_add_yes() -> None:
        try:
            entry = add_project(
                str(input.project_add_path() or ""), str(input.project_add_name() or "")
            )
            wb.project_cwd.set(entry["path"])
            wb.refresh_threads()
            wb.touch_sidebar()
            ui.modal_remove()
            wb.settings_status.set(f"已添加项目：{entry['name']}")
        except (ValueError, OSError) as exc:
            wb.settings_status.set(f"添加失败：{exc}")
    def load_picker(path: str) -> None:
        """列目录；失败时保留上一个位置并把原因写在面板里。"""
        try:
            resolved = browse_start(path)
            entries = list_directories(resolved)
        except (OSError, ValueError) as exc:
            wb.picker_error.set(f"无法打开：{exc}")
            return
        wb.picker_path.set(resolved)
        wb.picker_parent.set(parent_of(resolved) or "")
        wb.picker_dirs.set(entries)
        wb.picker_drives.set([])
        wb.picker_error.set("")

    @reactive.effect
    @reactive.event(input.project_add_open)
    def project_add_open() -> None:
        """打开进程内目录选择器；Windows 先列盘符。"""
        wb.picker_open.set(True)
        if os.name == "nt":
            wb.picker_path.set("")
            wb.picker_parent.set("")
            wb.picker_dirs.set([])
            wb.picker_drives.set(windows_drives())
            wb.picker_error.set("")
            return
        load_picker(str(wb.read(wb.project_cwd) or ""))

    @reactive.effect
    @reactive.event(input.picker_close)
    def picker_close() -> None:
        wb.picker_open.set(False)
        wb.picker_error.set("")

    @reactive.effect
    @reactive.event(input.picker_enter)
    def picker_enter() -> None:
        value = str(input.picker_enter() or "")
        if value:
            load_picker(value)

    @reactive.effect
    @reactive.event(input.picker_up)
    def picker_up() -> None:
        parent = wb.read(wb.picker_parent)
        if parent:
            load_picker(parent)
        elif os.name == "nt":
            wb.picker_path.set("")
            wb.picker_parent.set("")
            wb.picker_dirs.set([])
            wb.picker_drives.set(windows_drives())
            wb.picker_error.set("")

    @reactive.effect
    @reactive.event(input.picker_go)
    def picker_go() -> None:
        value = str(input.picker_path() or "").strip()
        if value:
            load_picker(value)

    @reactive.effect
    @reactive.event(input.picker_mkdir)
    def picker_mkdir() -> None:
        current = wb.read(wb.picker_path)
        name = str(input.picker_new_name() or "").strip()
        if not current:
            wb.picker_error.set("先进入一个目录再新建")
            return
        try:
            created = create_directory(current, name)
        except (OSError, ValueError) as exc:
            wb.picker_error.set(f"新建失败：{exc}")
            return
        ui.update_text("picker_new_name", value="", session=session)
        load_picker(created)

    @reactive.effect
    @reactive.event(input.picker_confirm)
    def picker_confirm() -> None:
        current = wb.read(wb.picker_path)
        if not current:
            wb.picker_error.set("请选择一个目录")
            return
        try:
            entry = add_project(current, Path(current).name)
        except (ValueError, OSError) as exc:
            wb.picker_error.set(f"添加失败：{exc}")
            return
        wb.picker_open.set(False)
        wb.project_cwd.set(entry["path"])
        wb.refresh_threads()
        wb.touch_sidebar()
        wb.settings_status.set(f"已添加项目：{entry['name']}")


    @reactive.effect
    @reactive.event(input.project_remove)
    def project_remove() -> None:
        path = str(input.project_remove() or "")
        if not path or path == "None":
            return
        busy = [
            meta
            for meta in wb.runtime.thread_meta.values()
            if meta.cwd
            and Path(meta.cwd).resolve() == Path(path).resolve()
            and meta.sid in wb.runtime.generating_sessions
        ]
        if busy:
            wb.settings_status.set("该项目有正在运行的会话，请先停止")
            return
        try:
            remove_project(path)
        except (ValueError, OSError) as exc:
            wb.settings_status.set(f"移除失败：{exc}")
            return
        if (
            wb.read(wb.project_cwd)
            and Path(wb.read(wb.project_cwd)).resolve() == Path(path).resolve()
        ):
            remaining = project_paths()
            wb.project_cwd.set(remaining[0] if remaining else "")
        wb.touch_sidebar()

    # ── 输出 ──────────────────────────────────────────────────────────────────

    @output
    @render.ui
    def project_picker() -> Any:
        return build_picker_panel(
            open=bool(wb.picker_open.get()),
            path=wb.picker_path.get(),
            parent=wb.picker_parent.get(),
            directories=wb.picker_dirs.get(),
            drives=wb.picker_drives.get(),
            error=wb.picker_error.get(),
        )

    @output
    @render.ui
    def settings_panel() -> Any:
        wb.sidebar_revision.get()  # 项目/服务商变更后需要重绘
        return build_settings(
            open=bool(wb.settings_open.get()),
            providers=providers(),
            runners=discover_runners(),
            runner_selected=runner_choice(),
            runner_hint=binary_problem() or "",
            platform_text=describe_platform(),
            binary_name=BINARY.name,
            provider_selected=wb.provider_selected.get(),
            provider_mode=wb.provider_mode.get(),
            status=wb.settings_status.get(),
        )
