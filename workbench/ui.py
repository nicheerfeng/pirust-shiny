"""呈现层：页面骨架、侧栏、设置面板、输入区、进程内目录选择器。

只有两个出口：
    build_app_ui(...)       整页结构（含独立页面壳与离线资源）
    build_*_panel(state)    各分区，参数即数据，不读响应式

全部采用离线内联 SVG 图标（icons.py）与 --td-* 莫兰迪语义变量。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from htmltools import HTMLDependency
from shiny import ui

from .config import MAX_PROVIDER_MODELS, THINKING_LEVELS, project_groups
from .icons import pr_icon
from .kernel import ASSET_DIR, MODEL_PROTOCOLS
from .transcript import ChatRuntime, ThreadMeta

TITLE = "选择项目目录"


# ── 资源依赖与控件 ────────────────────────────────────────────────────────────


# 挂载工作台的离线本地资源，零外部 CDN 依赖。
def _panel_dependency() -> HTMLDependency:
    return HTMLDependency(
        name="pirust-workbench",
        version="2.0.0",
        source={"subdir": str(ASSET_DIR)},
        stylesheet=[
            {"href": "tokens.css"},
            {"href": "chat.css"},
            {"href": "app.css"},
            {"href": "settings.css"},
            {"href": "workspace.css"},
        ],
        script=[
            {"src": "marked.min.js"},
            {"src": "chat_renderer.js"},
            {"src": "workspace.js"},
            {"src": "app.js"},
        ],
    )


def localized(text: str, english: str, traditional: str) -> Any:
    return ui.span(
        text,
        data_language_en=english,
        data_language_hant=traditional,
        data_language_hans=text,
    )


def choices(values: list[str], empty_label: str | None = None) -> dict[str, str]:
    return {
        v: (empty_label if v == "" and empty_label is not None else v) for v in values
    }


def wbtn(label: Any, event: str, *, kind: str = "primary", icon: str = "") -> Any:
    """统一按钮：primary / ghost / icon，全部走 wbtn 样式，不用框架默认按钮。"""
    return ui.tags.button(
        (pr_icon(icon) if icon else None),
        label,
        type="button",
        class_=f"wbtn wbtn-{kind}",
        onclick=f"Shiny.setInputValue({json.dumps(event)}, Math.random(), {{priority: 'event'}})",
    )


def action_button(input_id: str, label: Any, class_name: str = "pr-modal-btn") -> Any:
    return ui.tags.button(
        label,
        type="button",
        class_=class_name,
        onclick=f"Shiny.setInputValue({json.dumps(input_id)}, Math.random(), {{priority: 'event'}})",
    )


def settings_row(
    label: str,
    control: Any = None,
    *,
    description: Any = None,
    children: Any = None,
) -> Any:
    """一行设置：左侧名称（可带说明），右侧控件；children 为整行宽的内容。"""
    left = ui.div(
        ui.div(label, class_="settings-row-label"),
        (ui.div(description, class_="settings-row-desc") if description else None),
        class_="settings-row-main",
    )
    head = ui.div(
        left,
        (
            ui.div(control, class_="settings-row-control")
            if control is not None
            else None
        ),
        class_="settings-row-head",
    )
    return ui.div(
        head,
        (
            ui.div(children, class_="settings-row-body")
            if children is not None
            else None
        ),
        class_="settings-row",
    )


def total_tokens(value: Any) -> int:
    if not isinstance(value, dict):
        return 0
    try:
        return int(value.get("totalTokens") or value.get("total_tokens") or 0)
    except (TypeError, ValueError):
        return 0


# ── 侧栏 ──────────────────────────────────────────────────────────────────────


def thread_state(runtime: ChatRuntime, sid: str) -> Any:
    """运行态只用动效表达：运行中是滑动竖条，载入中是呼吸点，空闲不占位。"""
    if runtime.is_generating(sid):
        return ui.div(ui.div(class_="thread-state-bar"), class_="thread-state is-run")
    if runtime.is_loading(sid):
        return ui.div(
            *[ui.span(class_="thread-state-dot") for _ in range(3)],
            class_="thread-state is-load",
        )
    return None


def thread_row(
    item: ThreadMeta,
    active_sid: str,
    runtime: ChatRuntime,
    *,
    archived: bool = False,
) -> Any:
    active = " active" if item.sid == active_sid else ""

    def row_action(name: str, icon_name: str, title: str) -> Any:
        payload = json.dumps({"sid": item.sid, "action": name})
        return ui.tags.button(
            pr_icon(icon_name),
            type="button",
            class_=f"thread-row-action thread-row-action-{name}",
            title=title,
            onclick=(
                "event.stopPropagation();"
                f"Shiny.setInputValue('pr_thread_action', {payload}, {{priority: 'event'}})"
            ),
        )

    return ui.div(
        ui.div(
            ui.div(
                ui.tags.img(
                    src="ai-static/pi-rust-logo.svg",
                    alt="",
                    aria_hidden="true",
                    class_="thread-provider-icon",
                    title="Pi Rust",
                ),
                ui.tags.span(item.title, class_="thread-title-text"),
                class_="thread-title",
            ),
            class_="thread-main",
            onclick=f"Shiny.setInputValue('pr_thread_select', {json.dumps(item.sid)}, {{priority: 'event'}})",
        ),
        ui.div(
            *(
                (
                    row_action("unarchive", "arrow-counterclockwise", "恢复到项目"),
                    row_action("export", "box-arrow-down", "导出 Markdown"),
                    row_action("export_json", "filetype-json", "导出结构化会话"),
                )
                if archived
                else (
                    row_action("rename", "pencil", "重命名"),
                    row_action("fork", "git", "从末尾分叉"),
                    row_action("export", "box-arrow-down", "导出 Markdown"),
                    row_action("export_json", "filetype-json", "导出结构化会话"),
                    row_action("archive", "archive", "归档"),
                )
            ),
            class_="thread-row-actions",
        ),
        thread_state(runtime, item.sid),
        {"data-sid": item.sid},
        class_=f"thread-row{active}" + (" is-archived" if archived else ""),
    )


def thread_rows(
    items: list[ThreadMeta],
    active_sid: str,
    runtime: ChatRuntime,
    root_limit: int | None = None,
    placeholder: bool = True,
    *,
    archived: bool = False,
) -> list[Any]:
    rows = [
        thread_row(item, active_sid, runtime, archived=archived)
        for item in items[:root_limit]
        if item.sid
    ]
    if not rows and placeholder:
        rows.append(ui.div("还没有会话", class_="thread-row"))
    return rows


# 侧栏首行保留一个主操作，搜索按需展开，不再占据一整行。
def sidebar_toolbar() -> Any:
    return ui.div(
        ui.span(localized("会话", "Sessions", "對話"), class_="side-toolbar-title"),
        ui.tags.button(
            pr_icon("plus-lg"),
            localized("新会话", "New session", "新對話"),
            id="pr_new_thread",
            type="button",
            class_="side-tool side-tool-primary",
            onclick="Shiny.setInputValue('pr_new_thread', Math.random(), {priority: 'event'})",
        ),
        ui.tags.button(
            pr_icon("search"),
            id="pr_toggle_search",
            type="button",
            class_="side-tool side-tool-icon",
            title="搜索会话",
            aria_label="搜索会话",
            aria_expanded="false",
            aria_controls="pr_search_panel",
            onclick="Shiny.setInputValue('pr_toggle_search', Math.random(), {priority: 'event'})",
        ),
        class_="side-toolbar",
        role="group",
        aria_label="会话操作",
    )


# 项目区动作固定在列表外，滚动时仍可刷新或添加项目。
def sidebar_head() -> Any:
    return ui.div(
        localized("项目", "Projects", "專案"),
        ui.div(
            ui.tags.button(
                pr_icon("arrow-clockwise"),
                id="pr_refresh_threads",
                type="button",
                class_="side-tool side-tool-icon",
                title="刷新会话列表",
                aria_label="刷新会话列表",
                onclick="Shiny.setInputValue('pr_refresh_threads', Math.random(), {priority: 'event'})",
            ),
            ui.tags.button(
                pr_icon("plus-lg"),
                type="button",
                class_="side-tool side-tool-icon",
                title="添加项目",
                aria_label="添加项目",
                onclick="Shiny.setInputValue('pr_project_add_open', Math.random(), {priority: 'event'})",
            ),
            class_="side-head-actions",
        ),
        class_="side-head",
    )


# 排序只用手柄；删除按钮紧挨新建会话，确认在当前项目行内完成。
def project_section(
    entry: dict,
    items: list[ThreadMeta],
    active_sid: str,
    runtime: ChatRuntime,
    *,
    collapsed: bool,
    expanded: bool,
    sortable: bool,
) -> Any:
    is_open = not collapsed
    rows: list[Any] = []
    if is_open:
        rows = thread_rows(
            items, active_sid, runtime, None if expanded else 8, placeholder=False
        )
        if len(items) > 8:
            rows.append(
                ui.tags.button(
                    "收起" if expanded else f"显示更多（{len(items) - 8}）",
                    class_="thread-more",
                    onclick="Shiny.setInputValue('pr_toggle_project_threads_more', Math.random(), {priority: 'event'})",
                )
            )
    toggle = f"Shiny.setInputValue('pr_toggle_project', {json.dumps(entry['path'])}, {{priority: 'event'}})"
    return ui.div(
        ui.div(
            ui.tags.button(
                pr_icon("chevron-down" if is_open else "chevron-right", extra_class="project-caret"),
                ui.span(
                    pr_icon("folder2-open" if is_open else "folder2"),
                    class_="folder-icon",
                ),
                ui.span(entry["name"], class_="folder-name"),
                ui.span(str(len(items)), class_="folder-count") if items else None,
                type="button",
                class_="project-name-btn",
                aria_expanded="true" if is_open else "false",
                title=entry["path"],
                onclick=toggle,
            ),
            ui.div(
                ui.tags.button(
                    pr_icon("grip"),
                    type="button",
                    class_="project-action project-grip",
                    data_pr_project_grip="",
                    title="按住拖动排序，也可用 ↑ / ↓ 移动",
                    aria_label=f"调整项目顺序：{entry['name']}（上下方向键）",
                ) if sortable else None,
                ui.tags.button(
                    pr_icon("plus-lg"),
                    type="button",
                    class_="project-action",
                    title="在此项目新建会话",
                    aria_label="在此项目新建会话",
                    onclick=(
                        "Shiny.setInputValue('pr_new_thread', "
                        f"{{cwd: {json.dumps(entry['path'])}}}, {{priority: 'event'}})"
                    ),
                ),
                ui.tags.button(
                    pr_icon("trash3"),
                    type="button",
                    class_="project-action is-danger",
                    title="删除项目（仅移除挂载）",
                    aria_label=f"删除项目：{entry['name']}",
                    aria_expanded="false",
                    data_pr_project_remove="open",
                ),
                class_="project-actions",
            ),
            class_="folder-row",
        ),
        ui.div(
            ui.span("仅移除挂载，保留文件和会话。"),
            ui.div(
                ui.tags.button(
                    "取消", type="button", class_="side-tool", data_pr_project_remove="cancel",
                ),
                ui.tags.button(
                    "确认删除", type="button", class_="side-tool is-danger", data_pr_project_remove="confirm",
                ),
                class_="project-remove-actions",
            ),
            class_="project-remove-confirm",
            role="group",
            aria_label=f"确认删除项目：{entry['name']}",
            hidden=True,
        ),
        ui.div(*rows, class_="thread-list") if rows else None,
        class_="side-section project-section",
        data_project_path=entry["path"],
    )


def empty_projects() -> Any:
    return ui.div(
        ui.div("还没有项目", class_="side-empty-title"),
        ui.div("添加一个目录作为项目，会话按项目归类", class_="side-empty-desc"),
        ui.tags.button(
            pr_icon("folder-plus"),
            ui.span("添加项目"),
            type="button",
            class_="side-empty-btn",
            onclick="Shiny.setInputValue('pr_project_add_open', Math.random(), {priority: 'event'})",
        ),
        class_="side-empty",
    )


# 加载时只替换列表内容，不重复渲染固定的项目工具栏。
def sidebar_skeleton() -> Any:
    return ui.div(
        ui.div(
            ui.div("正在载入会话", class_="thread-loading-label"),
            *[
                ui.div(
                    ui.div(class_="thread-skel-title"),
                    ui.div(class_="thread-skel-badge"),
                    class_="thread-skeleton",
                )
                for _ in range(3)
            ],
            class_="thread-loading",
        ),
        class_="sidebar-scroll",
    )


# 按挂载顺序显示未归档会话；已归档区只在正常浏览时传入。
def build_sidebar(
    *,
    threads: list[ThreadMeta],
    archived: list[ThreadMeta],
    projects: list[dict],
    active_sid: str,
    runtime: ChatRuntime,
    keyword: str = "",
    collapsed: frozenset[str] = frozenset(),
    expanded: bool = False,
    loading: bool = False,
    hits: list[dict] | None = None,
) -> Any:
    """只显示挂在项目下的会话：移除项目即从界面消失。"""
    if loading and not threads:
        return sidebar_skeleton()

    def match(item: ThreadMeta) -> bool:
        return (
            not keyword or keyword in item.title.lower() or keyword in item.sid.lower()
        ) and bool(item.cwd)

    mounted = {
        str(Path(entry["path"]).resolve()).casefold(): entry for entry in projects
    }
    visible = [
        item
        for item in threads
        if match(item) and str(Path(item.cwd).resolve()).casefold() in mounted
    ]
    buckets: dict[str, list[ThreadMeta]] = {}
    for item in visible:
        buckets.setdefault(str(Path(item.cwd).resolve()).casefold(), []).append(item)

    sections = []
    sortable = not keyword and len(mounted) > 1
    for group_name, entries in project_groups(list(mounted.values())):
        rows = [
            project_section(
                entry,
                buckets.get(str(Path(entry["path"]).resolve()).casefold(), []),
                active_sid,
                runtime,
                collapsed=entry["path"] in collapsed,
                expanded=expanded,
                sortable=sortable,
            )
            for entry in entries
        ]
        if group_name:
            sections.append(
                ui.div(
                    ui.div(group_name, class_="side-section-title"),
                    *rows,
                    class_="project-repository",
                )
            )
        else:
            sections.extend(rows)
    if not projects:
        sections.append(empty_projects())
    visible_hits = [
        hit
        for hit in hits or []
        if str(Path(hit["cwd"]).resolve()).casefold() in mounted
    ]
    if visible_hits:
        sections.insert(
            0,
            ui.div(
                ui.div("正文命中", class_="side-section-title"),
                ui.div(
                    *[search_hit(hit) for hit in visible_hits], class_="search-hits"
                ),
                class_="side-section",
            ),
        )

    archived_visible = [
        item
        for item in archived
        if item.cwd and str(Path(item.cwd).resolve()).casefold() in mounted
    ]
    if archived_visible:
        sections.append(
            ui.div(
                ui.div(
                    ui.span(
                        f"已归档（{len(archived_visible)}）", class_="side-section-title"
                    ),
                    ui.span("悬停行可恢复", class_="side-section-hint"),
                    class_="side-section-head",
                ),
                ui.div(
                    *thread_rows(
                        archived_visible,
                        active_sid,
                        runtime,
                        placeholder=False,
                        archived=True,
                    ),
                    class_="thread-list",
                ),
                class_="side-section",
            )
        )

    return ui.div(
        ui.div(*sections, class_="side-sections"),
        class_="sidebar-scroll",
    )


def search_hit(hit: dict) -> Any:
    sid = str(hit.get("sid") or "")
    payload = json.dumps({"sid": sid, "entry": hit.get("entry", "")})
    role = "我" if str(hit.get("role") or "") == "user" else "助手"
    return ui.div(
        ui.div(
            ui.span(str(hit.get("title") or "未命名会话"), class_="search-hit-title"),
            ui.span(role, class_="search-hit-role"),
            class_="search-hit-head",
        ),
        ui.div(str(hit.get("snippet") or ""), class_="search-hit-snippet"),
        class_="search-hit",
        onclick=f"Shiny.setInputValue('pr_search_jump', {payload}, {{priority: 'event'}})",
    )


def picker_row(entry: dict) -> Any:
    return ui.div(
        pr_icon("folder2"),
        ui.span(str(entry.get("name") or "")),
        class_="picker-row",
        title=str(entry.get("path") or ""),
        onclick=(
            "Shiny.setInputValue('pr_picker_enter', "
            f"{json.dumps(str(entry.get('path') or ''))}, {{priority: 'event'}})"
        ),
    )


def build_picker_panel(
    *,
    open: bool,
    path: str,
    parent: str,
    directories: list[dict],
    drives: list[dict],
    error: str = "",
) -> Any:
    """进程内目录浏览器：列子目录、上下走、新建文件夹、选中即添加项目。"""
    active = " active" if open else ""
    up_button = (
        ui.tags.button(
            pr_icon("arrow-up"),
            type="button",
            class_="picker-icon-btn",
            title="上一级",
            onclick="Shiny.setInputValue('pr_picker_up', Math.random(), {priority: 'event'})",
        )
        if parent or (os.name == "nt" and path and len(drives) > 1)
        else None
    )
    drive_rows = (
        ui.div(
            *[
                picker_row({"name": drive["name"], "path": drive["path"]})
                for drive in drives
            ],
            class_="picker-drives",
        )
        if drives
        else None
    )
    return ui.div(
        ui.div(
            ui.div(
                ui.div(
                    localized(
                        "选择项目目录", "Select project folder", "選擇專案資料夾"
                    ),
                    class_="picker-title",
                ),
                ui.tags.button(
                    pr_icon("x-lg"),
                    type="button",
                    class_="picker-icon-btn",
                    title="关闭",
                    onclick="Shiny.setInputValue('pr_picker_close', Math.random(), {priority: 'event'})",
                ),
                class_="picker-head",
            ),
            ui.div(
                up_button,
                ui.input_text(
                    "pr_picker_path",
                    None,
                    value=path,
                    placeholder="输入路径后回车或点「前往」",
                ),
                ui.tags.button(
                    localized("前往", "Go", "前往"),
                    type="button",
                    class_="picker-go",
                    onclick="Shiny.setInputValue('pr_picker_go', Math.random(), {priority: 'event'})",
                ),
                class_="picker-pathbar",
            ),
            drive_rows,
            ui.div(
                *[picker_row(entry) for entry in directories],
                ui.div("这个目录下没有子文件夹", class_="picker-empty")
                if not directories
                else None,
                class_="picker-list",
            ),
            ui.div(
                ui.input_text("pr_picker_new_name", None, placeholder="新文件夹名"),
                ui.tags.button(
                    pr_icon("folder-plus"),
                    type="button",
                    class_="picker-icon-btn",
                    title="在当前位置新建",
                    onclick="Shiny.setInputValue('pr_picker_mkdir', Math.random(), {priority: 'event'})",
                ),
                class_="picker-mkdir",
            ),
            (ui.div(error, class_="picker-error") if error else None),
            ui.div(
                ui.tags.span(path, class_="picker-current"),
                ui.tags.button(
                    "取消",
                    type="button",
                    class_="pr-modal-btn",
                    onclick="Shiny.setInputValue('pr_picker_close', Math.random(), {priority: 'event'})",
                ),
                ui.tags.button(
                    localized("选择此目录", "Select folder", "選擇此資料夾"),
                    type="button",
                    class_="pr-modal-btn pr-modal-btn-primary",
                    onclick="Shiny.setInputValue('pr_picker_confirm', Math.random(), {priority: 'event'})",
                ),
                class_="picker-footer",
            ),
            class_="picker-sheet",
            onclick="event.stopPropagation()",
        ),
        class_=f"pr-modal picker-panel{active}",
        onclick="Shiny.setInputValue('pr_picker_close', Math.random(), {priority: 'event'})",
    )


# 仅提供未归档会话的搜索框，不再选择搜索范围。
def build_search_panel(*, open: bool) -> Any:
    active = " active" if open else ""
    return ui.div(
        ui.input_text("pr_thread_search", "搜索未归档会话", placeholder="搜索未归档会话的标题或正文"),
        class_=f"search-panel{active}",
    )


def build_chat_title(title: str) -> Any:
    return ui.div(title or "选择会话", class_="chat-card-title")


def build_attachment_preview(uploads: list[dict]) -> Any:
    if not uploads:
        return None
    return ui.div(
        *[
            ui.span(item.get("name", "文件"), class_="attachment-chip")
            for item in uploads
        ],
        class_="attachment-preview-row",
    )


# ── 设置面板 ──────────────────────────────────────────────────────────────────


# 单张模型卡：标题、标识副标题、复制/保存/删除按钮与模型 JSON 直编区。
def provider_model_card(model: dict, *, can_delete: bool) -> Any:
    model_id = str(model.get("id") or "")
    display_name = str(model.get("name") or "") or model_id or "新模型"
    return ui.div(
        ui.div(
            ui.div(
                ui.div(display_name, class_="provider-card-title", data_pr_card_title=""),
                ui.div(model_id or "填写下方 id", class_="provider-card-sub", data_pr_card_sub=""),
                class_="provider-card-ident",
            ),
            ui.div(
                ui.tags.button(
                    pr_icon("copy"),
                    type="button",
                    class_="wbtn wbtn-icon",
                    data_pr_model_op="copy",
                    title="复制模型 JSON",
                    aria_label=f"复制模型 {model_id}",
                ),
                ui.tags.button(
                    pr_icon("floppy"),
                    type="button",
                    class_="wbtn wbtn-icon",
                    data_pr_model_op="save",
                    title="保存配置",
                    aria_label=f"保存模型 {model_id}",
                ),
                ui.tags.button(
                    pr_icon("trash3"),
                    type="button",
                    class_="wbtn wbtn-icon wbtn-danger",
                    data_pr_model_op="delete",
                    title="删除模型" if can_delete else "服务商至少保留一个模型",
                    aria_label=f"删除模型 {model_id}",
                    disabled=not can_delete,
                ),
                class_="provider-actions",
            ),
            class_="provider-card-head",
        ),
        ui.tags.textarea(
            json.dumps(model, ensure_ascii=False, indent=2),
            class_="form-control provider-json-box",
            rows=11,
            spellcheck="false",
            aria_label=f"模型 {model_id} JSON 配置",
            data_pr_model_json="",
        ),
        class_="provider-grid-card is-model",
    )


# 公共配置卡（算作三列网格的第 1 张卡）：服务商标识、API Key 与公共连接 JSON。
def provider_public_card(name: str, config_of: dict, *, is_new: bool = False) -> Any:
    public_obj = (
        {
            "baseUrl": "https://api.example.com/v1",
            "api": MODEL_PROTOCOLS[0],
        }
        if is_new
        else {k: v for k, v in config_of.items() if k not in {"apiKey", "models"}}
    )
    title_node = (
        ui.tags.input(
            type="text",
            class_="form-control provider-name-input",
            placeholder="服务商标识（如 yyapi）",
            aria_label="服务商标识",
            spellcheck="false",
            data_pr_field="name",
        )
        if is_new
        else ui.span(name, class_="provider-card-title")
    )
    return ui.div(
        ui.div(
            ui.div(
                ui.span("公共", class_="provider-card-badge"),
                title_node,
                class_="provider-card-ident-inline",
            ),
            ui.div(
                ui.tags.button(
                    pr_icon("floppy"),
                    type="button",
                    class_="wbtn wbtn-icon",
                    data_pr_provider_op="save",
                    title="保存服务商与全部模型",
                    aria_label=f"保存服务商 {name}" if name else "保存新服务商",
                ),
                ui.tags.button(
                    pr_icon("x-lg") if is_new else pr_icon("trash3"),
                    type="button",
                    class_="wbtn wbtn-icon" + ("" if is_new else " wbtn-danger"),
                    data_pr_provider_op="cancel-new" if is_new else "delete",
                    title="取消新建" if is_new else "删除服务商",
                    aria_label="取消新建" if is_new else f"删除服务商 {name}",
                ),
                class_="provider-actions",
            ),
            class_="provider-card-head",
        ),
        ui.div(
            ui.span("API Key", class_="provider-key-label"),
            ui.tags.input(
                type="password",
                class_="form-control provider-key-input",
                placeholder="sk-..." if is_new else "留空保留原密钥",
                autocomplete="new-password",
                aria_label="API Key",
                data_pr_field="apiKey",
            ),
            ui.tags.button(
                pr_icon("eye"),
                type="button",
                class_="wbtn wbtn-icon",
                data_pr_provider_op="toggle-key",
                title="显示或隐藏密钥",
                aria_label="显示或隐藏密钥",
                aria_pressed="false",
            ),
            class_="provider-key-row",
        ),
        ui.tags.textarea(
            json.dumps(public_obj, ensure_ascii=False, indent=2),
            class_="form-control provider-json-box",
            rows=9,
            spellcheck="false",
            aria_label="服务商公共配置 JSON",
            data_pr_public_json="",
        ),
        class_="provider-grid-card is-public",
    )


# 单个选定服务商的内容区：次级清单工具条 + 三列横向可滚卡片网格。
def provider_pane(
    name: str, config_of: dict, *, active: bool, is_new: bool = False
) -> Any:
    starter = {
        "id": "",
        "name": "",
        "input": ["text"],
        "reasoning": False,
        "contextWindow": 128000,
        "maxTokens": 8192,
    }
    models = [starter] if is_new else list(config_of.get("models") or [])
    at_limit = len(models) >= MAX_PROVIDER_MODELS
    return ui.div(
        ui.div(
            ui.span(
                f"公共配置与模型清单 · {len(models)} 个模型",
                class_="provider-meta",
                data_pr_model_count="",
            ),
            ui.tags.button(
                pr_icon("plus-lg"),
                "新增模型",
                type="button",
                class_="wbtn wbtn-ghost",
                data_pr_provider_op="add-model",
                disabled=at_limit,
                title=f"最多保存 {MAX_PROVIDER_MODELS} 个模型" if at_limit else None,
            ),
            class_="provider-subhead",
        ),
        ui.div(
            ui.div(
                provider_public_card(name, config_of, is_new=is_new),
                *[
                    provider_model_card(
                        model,
                        can_delete=is_new or len(models) > 1,
                    )
                    for model in models
                ],
                class_="provider-cards-grid",
                data_pr_cards_grid="",
            ),
            class_="provider-cards-scroll",
        ),
        hidden=not active,
        class_="provider-pane",
        data_pr_provider=name,
        data_pr_provider_new="" if is_new else None,
    )


# 模型设置页：顶栏 + 胶囊服务商切换条 + 单服务商三列卡片区。
def provider_cards(providers: dict, expanded: str = "") -> Any:
    active = expanded if expanded in providers else next(iter(providers), "")
    tabs = [
        ui.tags.button(
            ui.span(name),
            ui.span(str(len(cfg.get("models") or [])), class_="provider-tab-count"),
            type="button",
            class_="provider-tab" + (" is-active" if name == active else ""),
            data_pr_tab=name,
        )
        for name, cfg in providers.items()
    ]
    new_tab = ui.tags.button(
        ui.span("新建服务商"),
        type="button",
        class_="provider-tab" + (" is-active" if not providers else ""),
        data_pr_tab="__new__",
        hidden=bool(providers),
    )
    return ui.div(
        ui.div(
            ui.div(
                ui.tags.h3(f"模型服务商（{len(providers)}）", class_="provider-page-title"),
                ui.div("密钥只存在本机 · 每排 3 张卡片直编 JSON，保存后立即生效", class_="provider-meta"),
                class_="provider-identity",
            ),
            ui.tags.button(
                pr_icon("plus-lg"),
                "添加服务商",
                type="button",
                class_="wbtn " + ("wbtn-ghost" if providers else "wbtn-primary"),
                data_pr_provider_op="open-new",
            ),
            class_="provider-page-head",
        ),
        ui.div(*tabs, new_tab, class_="provider-tabs"),
        provider_pane("", {}, active=not providers, is_new=True),
        *[
            provider_pane(name, cfg, active=name == active)
            for name, cfg in providers.items()
        ],
        class_="provider-list",
    )


# 通用页合并运行器与外观，保存提示单独更新以保留输入。
def build_settings(
    *,
    open: bool,
    providers: dict,
    runners: list[dict],
    runner_selected: str,
    runner_hint: str,
    platform_text: str,
    binary_name: str,
    provider_expanded: str = "",
    section: str = "general",
    appearance: dict[str, str] | None = None,
    system_prompt: str = "",
) -> Any:
    appearance = appearance or {}
    active = " active" if open else ""
    active_section = section if section in {"general", "models", "prompts"} else "general"
    runner_options = {"": "自动（按当前系统）"}
    for item in runners:
        suffix = "" if item["matches_host"] else " · 非本机平台"
        runner_options[item["id"]] = f"{item['label']}{suffix}"

    runner_state = (
        ui.span("不可用", class_="settings-pill is-bad")
        if runner_hint
        else ui.span("就绪", class_="settings-pill is-ok")
    )
    runner_body = ui.div(
        ui.tags.h3(localized("运行器", "Runtime", "執行器"), class_="settings-block-title mb-0"),
        ui.div(
            settings_row(
                "当前平台",
                ui.span(platform_text, class_="settings-mono"),
                description="决定「自动」时加载哪个可执行文件",
            ),
            settings_row(
                "运行器",
                ui.input_select(
                    "pr_settings_runner",
                    None,
                    choices=runner_options,
                    selected=runner_selected,
                ),
            ),
            settings_row(
                "状态",
                runner_state,
                description=runner_hint or f"已加载 {binary_name}",
            ),
            class_="settings-card",
        ),
        class_="settings-block",
    )

    prompts_body = ui.div(
        ui.div(
            settings_row(
                localized("提示词内容", "Prompt content", "提示詞內容"),
                description=localized(
                    "保存后自动追加到运行器默认提示词；留空则仅使用默认提示词。",
                    "Saved text is automatically appended to the runtime defaults. Leave it blank to use only the defaults.",
                    "儲存後自動附加至執行器預設提示詞；留空則只使用預設提示詞。",
                ),
                children=ui.div(
                    ui.input_text_area(
                        "pr_system_prompt_content",
                        None,
                        value=system_prompt,
                        rows=12,
                        placeholder="例如：请始终使用简体中文回复；修改代码前先简要说明方案。",
                    ),
                    class_="settings-prompt",
                ),
            ),
            ui.div(
                wbtn(
                    localized("保存系统提示词", "Save prompt", "儲存系統提示詞"),
                    "pr_save_system_prompt",
                    kind="primary",
                ),
                class_="settings-card-actions",
            ),
            class_="settings-card",
        ),
        class_="settings-stack",
    )

    appearance_body = ui.div(
        ui.tags.h3(localized("外观", "Appearance", "外觀"), class_="settings-block-title mb-0"),
        ui.div(
            settings_row(
                localized("界面语言", "Interface language", "介面語言"),
                ui.input_select(
                    "pr_workspace_language",
                    None,
                    choices={
                        "zh-Hans": "简体中文",
                        "zh-Hant": "繁體中文",
                        "en": "English",
                    },
                    selected=appearance.get("language", "zh-Hans"),
                ),
            ),
            settings_row(
                "信息密度",
                ui.input_select(
                    "pr_workspace_density",
                    None,
                    choices={"normal": "标准", "compact": "紧凑"},
                    selected=appearance.get("density"),
                ),
            ),
            settings_row(
                "对话字号",
                ui.input_select(
                    "pr_workspace_font",
                    None,
                    choices={"normal": "标准", "large": "加大"},
                    selected=appearance.get("font"),
                ),
            ),
            class_="settings-card",
        ),
        class_="settings-block",
    )
    general_body = ui.div(
        runner_body,
        appearance_body,
        ui.div(
            wbtn(
                localized("保存通用设置", "Save general settings", "儲存通用設定"),
                "pr_save_general",
                kind="primary",
            ),
            class_="settings-actions",
        ),
        class_="settings-stack",
    )

    rail = ui.div(
        *[
            ui.tags.button(
                label,
                type="button",
                class_="settings-rail-item"
                + (" is-active" if name == active_section else ""),
                aria_current="page" if name == active_section else None,
                onclick=(
                    "Shiny.setInputValue('pr_settings_section', "
                    f"{json.dumps(name)}, {{priority: 'event'}})"
                ) if name != active_section else None,
            )
            for name, label in (
                ("general", localized("通用", "General", "通用")),
                ("models", localized("模型", "Models", "模型")),
                ("prompts", localized("系统提示词", "System Prompt", "系統提示詞")),
            )
        ],
        class_="settings-rail",
    )

    if active_section == "models":
        pane = provider_cards(providers, provider_expanded)
    elif active_section == "prompts":
        pane = prompts_body
    else:
        pane = general_body

    return ui.div(
        ui.div(
            ui.div(
                ui.div(
                    localized("设置", "Settings", "設定"),
                    class_="settings-sheet-title",
                ),
                ui.span(ui.output_text("pr_settings_status", inline=True), class_="settings-status", role="status"),
                ui.tags.button(
                    pr_icon("x-lg"),
                    type="button",
                    class_="settings-sheet-close",
                    title="关闭",
                    aria_label="关闭",
                    onclick="Shiny.setInputValue('pr_cancel_settings', Math.random(), {priority: 'event'})",
                ),
                class_="settings-sheet-head",
            ),
            ui.div(
                rail,
                ui.div(pane, class_="settings-pane"),
                class_="settings-sheet-body",
            ),
            class_="settings-sheet",
        ),
        class_=f"pr-modal settings-panel{active}",
        data_pr_settings_section=active_section,
        onclick="if (event.target === this) Shiny.setInputValue('pr_cancel_settings', Math.random(), {priority: 'event'})",
    )


# ── 整页结构 ──────────────────────────────────────────────────────────────────


# 组装同一 DOM 内的会话工具栏、项目列表和聊天区。
def build_app_ui(
    *,
    catalog: list[dict],
    model_choices: dict[str, str],
    default_model: str,
    default_effort: str,
) -> Any:
    send_button = ui.tags.button(
        pr_icon("send"),
        {"aria-label": "发送"},
        id="pr_chat_compose_action",
        type="button",
        class_="btn btn-primary nb-send-btn",
        title="发送",
    )

    compose_toolbar = ui.div(
        ui.div(
            ui.input_file("pr_chat_attachments", None, multiple=True, button_label="附件"),
            ui.tags.button(
                pr_icon("paperclip"),
                type="button",
                class_="agent-attach-btn",
                title="添加附件",
                onclick="var f=document.querySelector('#pr_chat_attachments input[type=file]'); if(f) f.click();",
            ),
            class_="agent-attachment-pick",
        ),
        ui.div(
            ui.div(
                ui.input_select(
                    "pr_model",
                    None,
                    choices=model_choices or {"": "（没有可用模型）"},
                    selected=default_model,
                ),
                class_="model-select-hidden",
            ),
            ui.tags.button(
                ui.tags.span("选择模型", class_="model-picker-label"),
                pr_icon("chevron-expand"),
                type="button",
                class_="model-picker-btn",
                id="pr-model-picker-btn",
                **{"aria-haspopup": "listbox", "aria-expanded": "false"},
            ),
            ui.div(
                ui.div(
                    ui.tags.input(
                        type="search",
                        class_="model-search",
                        placeholder="搜索当前代理模型",
                        **{"aria-label": "搜索当前代理模型"},
                    ),
                    ui.div(class_="model-list", id="pr-model-list", role="listbox"),
                    class_="model-picker-pop",
                    id="pr-model-picker-pop",
                    hidden=True,
                ),
                class_="model-picker",
            ),
            class_="agent-config-select model-config",
        ),
        ui.div(
            ui.input_select(
                "pr_effort",
                None,
                choices=choices(list(THINKING_LEVELS)),
                selected=default_effort,
            ),
            class_="agent-config-select thinking-config",
        ),
        ui.tags.span("", class_="compose-context"),
        class_="compose-toolbar",
    )

    catalog_seed = ui.tags.script(
        json.dumps(
            {
                "items": [
                    {
                        "key": f"{i['provider']}/{i['id']}",
                        "name": i["name"],
                        "provider": i["provider"],
                        "id": i["id"],
                    }
                    for i in catalog
                ]
            },
            ensure_ascii=False,
        ).replace("<", "\\u003c"),
        type="application/json",
        id="pr-model-catalog-data",
    )

    shell = ui.div(
        ui.tags.aside(
            sidebar_toolbar(),
            ui.output_ui("pr_search_panel"),
            sidebar_head(),
            ui.output_ui("pr_sidebar_threads"),
            ui.output_ui("pr_sidebar_status"),
            ui.div(
                ui.tags.button(
                    pr_icon("gear"),
                    localized("设置", "Settings", "設定"),
                    id="pr_toggle_settings",
                    type="button",
                    class_="side-tool",
                    onclick="Shiny.setInputValue('pr_toggle_settings', Math.random(), {priority: 'event'})",
                ),
                ui.tags.button(
                    pr_icon("folder2-open"),
                    localized("项目文件", "Project files", "專案檔案"),
                    type="button",
                    class_="side-tool",
                    onclick="Shiny.setInputValue('pr_workspace_open', Math.random(), {priority: 'event'})",
                ),
                class_="pr-sidebar-footer",
            ),
            class_="pr-sidebar",
        ),
        ui.tags.main(
            ui.div(
                ui.card(
                    ui.card_header(
                        ui.div(
                            ui.output_ui("pr_chat_title"),
                            ui.tags.button(
                                pr_icon("diagram-3"),
                                type="button",
                                class_="chat-head-action",
                                title="会话分支：切换或从历史节点继续",
                                aria_label="会话分支",
                                onclick="Shiny.setInputValue('pr_branch_open', Math.random(), {priority: 'event'})",
                            ),
                            class_="chat-head",
                        ),
                    ),
                    ui.card_body(
                        ui.div(
                            ui.tags.div(
                                id="pr_chat_renderer_host", class_="nb-chat-host"
                            ),
                            ui.tags.div(
                                "选择一个会话，或点击「新会话」",
                                id="pr_chat_renderer_placeholder",
                                class_="nb-chat-placeholder",
                            ),
                            class_="nb-chat-stage",
                        ),
                        ui.div(
                            ui.input_submit_textarea(
                                "pr_chat_draft",
                                None,
                                placeholder="输入任务；输入 / 查看命令与技能…",
                                rows=3,
                                width="100%",
                                submit_key="enter",
                                button=send_button,
                                toolbar=compose_toolbar,
                            ),
                            ui.div(
                                id="pr-workbench-completions",
                                hidden=True,
                                class_="workbench-completions",
                            ),
                            ui.div(id="pr-workbench-queue", role="status"),
                            ui.output_ui("pr_attachment_preview"),
                            class_="chat-compose-shell",
                        ),
                    ),
                    class_="chat-card",
                ),
                class_="chat-workspace",
            ),
            class_="pr-main",
        ),
        ui.output_ui("pr_settings_panel"),
        ui.output_ui("pr_project_picker"),
        class_="pr-shell",
    )

    return ui.page_fillable(
        ui.busy_indicators.use(pulse=False),
        ui.div(
            _panel_dependency(),
            catalog_seed,
            shell,
            class_="pr-root",
        ),
        height="100dvh",
        padding=0,
        title="Pi Rust",
        fillable_mobile=True,
    )
