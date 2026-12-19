"""设置层：运行器、模型服务商、项目挂载与进程内目录选择器。

和事件层一样只借 Workbench 一个入口；设置面板的 HTML 由 ui.build_settings 生成。
"""

from __future__ import annotations

import contextlib
import os
from pathlib import Path
from typing import Any

from shiny import reactive, render, ui

from .config import (
    add_project,
    appearance,
    binary_problem,
    delete_provider,
    describe_platform,
    discover_runners,
    extensions_catalog,
    is_in_service_root,
    project_paths,
    providers,
    remove_project,
    reorder_projects,
    resolve_binary,
    runner_choice,
    save_extension_config,
    save_general_settings,
    save_service_root,
    save_system_prompt,
    service_root,
    split_projects_by_service_root,
    system_prompt,
)
from .config import (
    save_provider as write_provider,
)
from .kernel import (
    USER_EXTENSIONS_DIR,
    active_service_root,
    browse_start,
    create_directory,
    list_directories,
    parent_of,
    windows_drives,
)
from .state import Workbench
from .ui import build_picker_panel, build_settings, provider_cards


# 注册设置保存事件及面板输出。
def register_settings(wb: Workbench) -> None:
    input, output, session = wb.input, wb.output, wb.session

    # ── 打开与关闭 ────────────────────────────────────────────────────────────

    # 切换设置面板。
    @reactive.effect
    @reactive.event(input.pr_toggle_settings)
    def toggle_settings() -> None:
        wb.settings_open.set(not wb.settings_open.get())
        wb.settings_status.set("")

    # 关闭设置面板。
    @reactive.effect
    @reactive.event(input.pr_cancel_settings)
    def cancel_settings() -> None:
        wb.settings_open.set(False)
        wb.settings_status.set("")

    # 切换左侧设置栏目时清空旧提示。
    @reactive.effect
    @reactive.event(input.pr_settings_section)
    def switch_settings_section() -> None:
        wb.settings_status.set("")

    def _sync_after_service_root_change(new_root: str) -> None:
        current_cwd = str(wb.read(wb.project_cwd) or "")
        if not current_cwd or not is_in_service_root(current_cwd, Path(new_root)):
            visible_projects, _ = split_projects_by_service_root()
            wb.project_cwd.set(visible_projects[0]["path"] if visible_projects else "")
        wb.refresh_threads()
        wb.touch_sidebar()
        wb.touch_file_tree()

    # 同一页的运行器、服务根目录和外观以一次提交保存，并即时更新外观与工作区边界。
    @reactive.effect
    @reactive.event(input.pr_save_general)
    async def update_general_settings() -> None:
        runner = wb.read_input("pr_settings_runner")
        prev_root = service_root()
        root_input = wb.read_input("pr_service_root_input", prev_root)
        changed_runner = runner != runner_choice()
        try:
            save_general_settings(
                runner,
                wb.read_input("pr_workspace_density", "normal"),
                wb.read_input("pr_workspace_font", "normal"),
                wb.read_input("pr_workspace_language", "zh-Hans"),
                service_root_path=root_input,
            )
        except (ValueError, OSError) as exc:
            wb.settings_status.set(f"保存失败：{exc}")
            return
        new_root = service_root()
        changed_root = new_root != prev_root
        wb.settings_status.set("通用设置已保存")
        await session.send_custom_message("pr_workspace_appearance", appearance())
        if changed_root:
            _sync_after_service_root_change(new_root)
        elif changed_runner:
            try:
                wb.refresh_threads()
            except (ValueError, OSError) as exc:
                wb.notify(f"刷新会话失败：{exc}")
            wb.touch_sidebar()

    # ── 服务商（公共配置 JSON + 模型卡片列表统一落盘） ────────────────────────

    # 新建或保存当前服务商：接收公共配置对象、apiKey 与有序模型列表。
    @reactive.effect
    @reactive.event(input.pr_provider_save)
    async def save_provider() -> None:
        payload = input.pr_provider_save()
        if not isinstance(payload, dict) or not wb.settings_open.get():
            return
        name = str(payload.get("name") or "").strip()
        is_new = bool(payload.get("isNew"))
        public_cfg = payload.get("public")
        raw_models = payload.get("models")
        models = list(raw_models) if isinstance(raw_models, (list, tuple)) else []
        try:
            if not isinstance(public_cfg, dict):
                raise ValueError("公共配置必须是 JSON 对象")
            current = providers()
            if is_new and name in current:
                raise ValueError(f"服务商「{name}」已存在")
            if not is_new and name not in current:
                raise ValueError("该服务商已不存在")
            write_provider(
                name,
                {**public_cfg, "models": models},
                str(payload.get("apiKey") or ""),
            )
        except (ValueError, OSError) as exc:
            wb.settings_status.set(f"保存失败：{exc}")
            return
        wb.expanded_provider = name
        wb.settings_revision.set(wb.settings_revision.get() + 1)
        wb.settings_status.set(str(payload.get("message") or f"已保存服务商「{name}」"))
        await wb.push_model_catalog()

    # 删除整个服务商及其配置（不影响已有会话与存档）。
    @reactive.effect
    @reactive.event(input.pr_provider_delete)
    async def remove_provider() -> None:
        payload = input.pr_provider_delete()
        name = str(payload.get("name") if isinstance(payload, dict) else payload or "").strip()
        if not name or not wb.settings_open.get():
            return
        try:
            delete_provider(name)
        except (ValueError, OSError) as exc:
            wb.settings_status.set(f"删除失败：{exc}")
            return
        if wb.expanded_provider == name:
            wb.expanded_provider = ""
        wb.settings_revision.set(wb.settings_revision.get() + 1)
        wb.settings_status.set(f"已删除服务商：{name}")
        await wb.push_model_catalog()

    @reactive.effect
    @reactive.event(input.pr_model_catalog_request)
    async def model_catalog_request() -> None:
        with contextlib.suppress(RuntimeError, ValueError):
            await wb.push_model_catalog()

    # ── 项目 ──────────────────────────────────────────────────────────────────

    @reactive.effect
    @reactive.event(input.pr_project_add_yes)
    def project_add_yes() -> None:
        try:
            entry = add_project(
                str(input.pr_project_add_path() or ""),
                str(input.pr_project_add_name() or ""),
            )
            wb.project_cwd.set(entry["path"])
            wb.refresh_threads()
            wb.touch_sidebar()
            wb.settings_status.set(f"已添加项目：{entry['name']}")
        except (ValueError, OSError) as exc:
            wb.settings_status.set(f"添加失败：{exc}")

    def load_picker(path: str, *, unrestricted: bool | None = None) -> None:
        """列目录；失败时保留上一个位置并把原因写在面板里。"""
        allow_any = (
            wb.read(wb.picker_mode) == "service_root"
            if unrestricted is None
            else unrestricted
        )
        try:
            resolved = browse_start(path, unrestricted=allow_any)
            entries = list_directories(resolved, unrestricted=allow_any)
        except (OSError, ValueError) as exc:
            wb.picker_error.set(f"无法打开：{exc}")
            return
        wb.picker_path.set(resolved)
        wb.picker_parent.set(parent_of(resolved, unrestricted=allow_any) or "")
        wb.picker_dirs.set(entries)
        wb.picker_drives.set([])
        wb.picker_error.set("")

    @reactive.effect
    @reactive.event(input.pr_service_root_open)
    def service_root_open() -> None:
        """打开目录选择器以设置服务根目录：允许浏览本机任意盘符。"""
        wb.picker_mode.set("service_root")
        wb.picker_open.set(True)
        start = wb.read_input("pr_service_root_input", service_root())
        try:
            resolved = browse_start(start, unrestricted=True)
            entries = list_directories(resolved, unrestricted=True)
        except (OSError, ValueError):
            if os.name == "nt":
                wb.picker_path.set("")
                wb.picker_parent.set("")
                wb.picker_dirs.set([])
                wb.picker_drives.set(windows_drives(unrestricted=True))
                wb.picker_error.set("")
                return
            load_picker("", unrestricted=True)
            return
        wb.picker_path.set(resolved)
        wb.picker_parent.set(parent_of(resolved, unrestricted=True) or "")
        wb.picker_dirs.set(entries)
        wb.picker_drives.set([])
        wb.picker_error.set("")

    @reactive.effect
    @reactive.event(input.pr_project_add_open)
    def project_add_open() -> None:
        """打开进程内目录选择器；范围严格限制在当前服务根目录内。"""
        wb.picker_mode.set("project")
        wb.picker_open.set(True)
        root = str(active_service_root())
        current_cwd = str(wb.read(wb.project_cwd) or "")
        start = current_cwd if current_cwd and is_in_service_root(current_cwd, Path(root)) else root
        load_picker(start, unrestricted=False)

    @reactive.effect
    @reactive.event(input.pr_picker_close)
    def picker_close() -> None:
        wb.picker_open.set(False)
        wb.picker_error.set("")

    @reactive.effect
    @reactive.event(input.pr_picker_enter)
    def picker_enter() -> None:
        value = str(input.pr_picker_enter() or "")
        if value:
            load_picker(value)

    @reactive.effect
    @reactive.event(input.pr_picker_up)
    def picker_up() -> None:
        allow_any = wb.read(wb.picker_mode) == "service_root"
        parent = wb.read(wb.picker_parent)
        if parent:
            load_picker(parent, unrestricted=allow_any)
            return
        if allow_any and os.name == "nt":
            wb.picker_path.set("")
            wb.picker_parent.set("")
            wb.picker_dirs.set([])
            wb.picker_drives.set(windows_drives(unrestricted=True))
            wb.picker_error.set("")

    @reactive.effect
    @reactive.event(input.pr_picker_go)
    def picker_go() -> None:
        value = str(input.pr_picker_path() or "").strip()
        if value:
            load_picker(value)

    @reactive.effect
    @reactive.event(input.pr_picker_mkdir)
    def picker_mkdir() -> None:
        allow_any = wb.read(wb.picker_mode) == "service_root"
        current = wb.read(wb.picker_path)
        name = str(input.pr_picker_new_name() or "").strip()
        if not current:
            wb.picker_error.set("先进入一个目录再新建")
            return
        try:
            created = create_directory(current, name, unrestricted=allow_any)
        except (OSError, ValueError) as exc:
            wb.picker_error.set(f"新建失败：{exc}")
            return
        ui.update_text("pr_picker_new_name", value="", session=session)
        load_picker(created, unrestricted=allow_any)

    @reactive.effect
    @reactive.event(input.pr_picker_confirm)
    def picker_confirm() -> None:
        mode = wb.read(wb.picker_mode)
        current = str(input.pr_picker_path() or wb.read(wb.picker_path)).strip()
        if not current:
            wb.picker_error.set("请选择一个目录")
            return
        if mode == "service_root":
            try:
                resolved = save_service_root(current)
            except (ValueError, OSError) as exc:
                wb.picker_error.set(f"设置失败：{exc}")
                return
            wb.picker_open.set(False)
            wb.picker_error.set("")
            ui.update_text("pr_service_root_input", value=str(resolved), session=session)
            wb.settings_status.set(f"服务根目录已设置为：{resolved}")
            _sync_after_service_root_change(str(resolved))
            return
        try:
            entry = add_project(current, Path(current).name)
        except (ValueError, OSError) as exc:
            wb.picker_error.set(f"添加失败：{exc}")
            return
        wb.picker_open.set(False)
        wb.picker_error.set("")
        wb.project_cwd.set(entry["path"])
        wb.refresh_threads()
        wb.touch_sidebar()
        wb.settings_status.set(f"已添加项目：{entry['name']}")

    # 行内确认后只移除项目挂载，失败原因显示在侧栏而不弹窗。
    @reactive.effect
    @reactive.event(input.pr_project_remove)
    def project_remove() -> None:
        path = input.pr_project_remove()
        if not isinstance(path, str) or not path:
            return
        try:
            target = Path(path).resolve()
            if any(
                meta.sid in wb.runtime.generating_sessions
                and meta.cwd
                and Path(meta.cwd).resolve() == target
                for meta in wb.runtime.thread_meta.values()
            ):
                wb.notify("该项目有正在运行的会话，请先停止")
                return
            cwd = wb.project_cwd.get()
            was_current = bool(cwd and Path(cwd).resolve() == target)
            remove_project(path)
        except (ValueError, OSError, RuntimeError) as exc:
            wb.notify(f"移除挂载失败：{exc}")
            return
        if was_current:
            remaining = project_paths()
            wb.project_cwd.set(remaining[0] if remaining else "")
        wb.notify("已移除项目挂载")
        wb.touch_sidebar()

    # ── 输出 ──────────────────────────────────────────────────────────────────

    @output
    @render.ui
    def pr_project_picker() -> Any:
        if not wb.picker_open.get():
            return None
        return build_picker_panel(
            open=True,
            path=wb.picker_path.get(),
            parent=wb.picker_parent.get(),
            directories=wb.picker_dirs.get(),
            drives=wb.picker_drives.get(),
            error=wb.picker_error.get(),
            mode=wb.picker_mode.get(),
            service_root_path=service_root(),
        )

    # 保存单个扩展的启用状态与环境变量，并在下一回合自动重建运行器进程生效。
    @reactive.effect
    @reactive.event(input.pr_extension_save)
    def update_extension_settings() -> None:
        payload = input.pr_extension_save()
        if not isinstance(payload, dict) or not wb.settings_open.get():
            return
        ext_id = str(payload.get("id") or "").strip()
        enabled = bool(payload.get("enabled"))
        raw_env = payload.get("env")
        env = dict(raw_env) if isinstance(raw_env, dict) else {}
        try:
            saved = save_extension_config(ext_id, enabled=enabled, env=env)
        except (ValueError, OSError) as exc:
            wb.settings_status.set(f"扩展保存失败：{exc}")
            return
        wb.settings_revision.set(wb.settings_revision.get() + 1)
        state_text = "已启用" if saved["enabled"] else "已停用"
        wb.settings_status.set(f"扩展「{saved['title']}」{state_text}，将在下一回合自动生效")

    # 保存正文即启用自动追加，清空则恢复运行器默认。
    @reactive.effect
    @reactive.event(input.pr_save_system_prompt)
    def update_system_prompt() -> None:
        content = str(input.pr_system_prompt_content() or "")
        try:
            save_system_prompt(content)
        except (ValueError, OSError) as exc:
            wb.settings_status.set(f"保存失败：{exc}")
            return
        wb.settings_status.set(
            "系统提示词已保存，将在下一回合自动加载"
            if content.strip()
            else "自定义提示词已清除，下一回合使用默认提示词"
        )

    # 在列表输出发出后解锁排序，避免连续操作使用旧列表。
    async def finish_project_order() -> None:
        await session.send_custom_message("pr_project_order_done", {})

    # 接收完整顺序；Shiny 会把 WebSocket 数组转换成元组。
    @reactive.effect
    @reactive.event(input.pr_project_reorder)
    def save_project_order() -> None:
        payload = input.pr_project_reorder()
        paths = payload.get("paths") if isinstance(payload, dict) else None
        try:
            if not isinstance(paths, (tuple, list)) or any(
                not isinstance(path, str) for path in paths
            ):
                raise ValueError("项目顺序无效，请重新排序")
            reorder_projects(paths)
            wb.notify("项目顺序已保存")
        except (ValueError, OSError) as error:
            wb.notify(f"排序未保存：{error}")
        wb.touch_sidebar()
        session.on_flushed(finish_project_order)

    # 独立刷新保存反馈，不因报错重新绘制并清空表单。
    @output
    @render.text
    def pr_settings_status() -> str:
        return wb.settings_status.get()

    # 按当前设置页与服务商状态渲染面板；模型页在默认隐藏时也保持活跃，避免切换 Tab 空白。
    @output(suspend_when_hidden=False)
    @render.ui
    def pr_settings_models() -> Any:
        if not wb.settings_open.get():
            return None
        wb.settings_revision.get()
        return provider_cards(providers(), wb.expanded_provider)

    @output
    @render.ui
    def pr_settings_panel() -> Any:
        if not wb.settings_open.get():
            return None
        return build_settings(
            open=True,
            runners=discover_runners(),
            runner_selected=runner_choice(),
            runner_hint=binary_problem() or "",
            platform_text=describe_platform(),
            binary_name=resolve_binary().name,
            section=wb.read_input("pr_settings_section", "general"),
            appearance=appearance(),
            system_prompt=system_prompt(),
            service_root_value=service_root(),
            extensions=extensions_catalog(),
            extensions_dir=str(USER_EXTENSIONS_DIR),
        )
