"""呈现层：页面骨架、侧栏、设置面板、输入区、进程内目录选择器。

只有两个出口：
    build_app_ui(...)       整页结构（含独立页面壳与离线资源）
    build_*_panel(state)    各分区，参数即数据，不读响应式

全部采用离线内联 SVG 图标（icons.py）与 --td-* 莫兰迪语义变量。
"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
from typing import Any

from htmltools import HTMLDependency
from markdown_it import MarkdownIt
from shiny import ui

_SKILL_MD = MarkdownIt("commonmark", {"html": False}).disable("image")

from .config import (
    MAX_PROVIDER_MODELS,
    THINKING_LEVELS,
    project_groups,
    split_projects_by_service_root,
)
from .data import IMAGE_TYPES
from .icons import pr_icon
from .kernel import ASSET_DIR, MODEL_PROTOCOLS
from .transcript import ChatRuntime, ThreadMeta

TITLE = "选择项目目录"


# 读取内嵌 logo 为 data URL，避免子路径部署或浮窗搬家时出现破图。
def _logo_data_url() -> str:
    svg_path = ASSET_DIR / "pi-rust-logo.svg"
    try:
        encoded = base64.b64encode(svg_path.read_bytes()).decode("ascii")
        return f"data:image/svg+xml;base64,{encoded}"
    except OSError:
        return ""


_LOGO_DATA_URL = _logo_data_url()


# ── 控件 ──────────────────────────────────────────────────────────────────────


# 挂载工作台的离线本地资源，零外部 CDN 依赖。
def _panel_dependency() -> HTMLDependency:
    return HTMLDependency(
        name="pirust-workbench",
        version="3.0.1",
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
    running = runtime.is_generating(item.sid)
    return ui.div(
        ui.div(
            ui.div(
                ui.tags.img(
                    src=_LOGO_DATA_URL,
                    alt="",
                    aria_hidden="true",
                    class_="thread-provider-icon",
                    title="Pi Rust",
                ),
                ui.tags.span(item.title, class_="thread-title-text"),
                class_="thread-title",
            ),
            class_="thread-main",
            tabindex="0",
            **{"data-thread-select": item.sid},
        ),
        thread_state(runtime, item.sid),
        {
            "data-sid": item.sid,
            "data-archived": "1" if archived else "0",
            "data-running": "1" if running else "0",
            "data-title": item.title,
        },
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


# 侧栏首行改为纯搜索框：新建会话统一收口到各项目文件夹行内触发。
def sidebar_toolbar() -> Any:
    return ui.div(
        ui.div(
            pr_icon("search", extra_class="side-search-icon"),
            ui.input_text(
                "pr_thread_search",
                None,
                placeholder="搜索未归档会话的标题或正文…",
            ),
            class_="side-search-box",
        ),
        class_="side-toolbar side-toolbar-search",
        role="search",
        aria_label="搜索会话",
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


def empty_projects(*, has_hidden: bool = False) -> Any:
    desc = (
        "当前服务根目录内暂无已挂载项目；可在当前根目录内添加项目，或在「设置 → 通用」更换服务根目录"
        if has_hidden
        else "添加一个目录作为项目，会话按项目归类"
    )
    return ui.div(
        ui.div("当前根目录还没有项目" if has_hidden else "还没有项目", class_="side-empty-title"),
        ui.div(desc, class_="side-empty-desc"),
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

    visible_projects, hidden_projects = split_projects_by_service_root(projects)

    mounted = {
        str(Path(entry["path"]).resolve()).casefold(): entry
        for entry in visible_projects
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
    if not visible_projects:
        sections.append(empty_projects(has_hidden=bool(hidden_projects)))
    if hidden_projects:
        hidden_title = "\n".join(
            f"{item.get('name', '')}: {item.get('path', '')}" for item in hidden_projects
        )
        sections.append(
            ui.div(
                ui.span(
                    f"另有 {len(hidden_projects)} 个项目不在当前服务根目录内，已自动隐藏",
                    class_="side-hidden-root-text",
                ),
                class_="side-hidden-root-note",
                title=hidden_title,
            )
        )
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
    mode: str = "project",
    service_root_path: str = "",
) -> Any:
    """进程内目录浏览器：支持选择服务根目录（全盘）或添加项目（限定服务根目录内）。"""
    active = " active" if open else ""
    is_service_root = mode == "service_root"
    up_button = (
        ui.tags.button(
            pr_icon("arrow-up"),
            type="button",
            class_="picker-icon-btn",
            title="上一级",
            onclick="Shiny.setInputValue('pr_picker_up', Math.random(), {priority: 'event'})",
        )
        if parent or (os.name == "nt" and path and is_service_root)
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
    title_node = (
        localized("选择服务根目录", "Select service root", "選擇服務根目錄")
        if is_service_root
        else localized("选择项目目录", "Select project folder", "選擇專案資料夾")
    )
    scope_note = (
        ui.div(
            f"限定在服务根目录内：{service_root_path}",
            class_="picker-scope-note",
            title=service_root_path,
        )
        if not is_service_root and service_root_path
        else None
    )
    return ui.div(
        ui.div(
            ui.div(
                ui.div(title_node, class_="picker-title"),
                ui.tags.button(
                    pr_icon("x-lg"),
                    type="button",
                    class_="pr-dialog-close",
                    title="关闭",
                    aria_label="关闭",
                    onclick="Shiny.setInputValue('pr_picker_close', Math.random(), {priority: 'event'})",
                ),
                class_="picker-head",
            ),
            scope_note,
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


def build_chat_title(title: str) -> Any:
    return ui.div(title or "选择会话", class_="chat-card-title")


def _upload_preview_data_url(upload: dict[str, Any], name: str) -> str:
    suffix = Path(name).suffix.lower()
    mime = IMAGE_TYPES.get(suffix)
    if not mime:
        raw_mime = str(upload.get("type") or "").split(";")[0].strip().lower()
        if raw_mime in IMAGE_TYPES.values():
            mime = raw_mime
    if not mime:
        return ""
    datapath = str(upload.get("datapath") or "").strip()
    if not datapath:
        return ""
    path = Path(datapath)
    try:
        if not path.is_file() or path.stat().st_size > 6 * 1024 * 1024:
            return ""
        encoded = base64.b64encode(path.read_bytes()).decode("ascii")
        return f"data:{mime};base64,{encoded}"
    except OSError:
        return ""


def build_attachment_preview(uploads: list[dict]) -> Any:
    if not uploads:
        return ui.TagList()
    image_nodes: list[Any] = []
    file_chips: list[Any] = []
    for idx, item in enumerate(uploads):
        name = str(item.get("name") or "文件")
        preview_src = _upload_preview_data_url(item, name)
        if preview_src:
            image_nodes.append(
                ui.div(
                    ui.tags.button(
                        ui.tags.img(src=preview_src, alt=name),
                        type="button",
                        class_="nb-composer-thumb-btn",
                        title=f"点击查看大图 · {name}",
                        data_lightbox_src=preview_src,
                    ),
                    ui.tags.button(
                        pr_icon("x-lg"),
                        type="button",
                        class_="nb-composer-img-remove",
                        title="移除图片",
                        aria_label=f"移除 {name}",
                        data_pr_att_remove=str(idx),
                    ),
                    class_="nb-composer-img-item",
                )
            )
            continue
        file_chips.append(
            ui.span(
                ui.span(name, class_="attachment-chip-name", title=name),
                ui.tags.button(
                    pr_icon("x-lg"),
                    type="button",
                    class_="attachment-chip-remove",
                    title="移除附件",
                    aria_label=f"移除 {name}",
                    data_pr_att_remove=str(idx),
                ),
                class_="attachment-chip",
            )
        )
    parts: list[Any] = []
    if image_nodes:
        parts.append(ui.div(*image_nodes, class_="nb-composer-images"))
    if file_chips:
        parts.append(ui.div(*file_chips, class_="attachment-preview-row"))
    return ui.TagList(*parts)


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


# 渲染「扩展」设置页：内置扩展（含专用表单）+ 自动扫描的用户扩展通用卡片。
def extensions_section(extensions: list[dict], custom_dir: str = "") -> Any:
    cards: list[Any] = []
    for item in extensions:
        ext_id = str(item.get("id") or "")
        enabled = bool(item.get("enabled"))
        source = str(item.get("source") or "custom")
        tools = list(item.get("tools") or [])
        fields = list(item.get("fields") or [])
        env_map = item.get("env") if isinstance(item.get("env"), dict) else {}

        badge_text = "内置" if source == "builtin" else "自定义"
        badge_cls = "ext-badge is-builtin" if source == "builtin" else "ext-badge is-custom"

        toggle_control = ui.tags.label(
            ui.tags.input(
                type="checkbox",
                checked="checked" if enabled else None,
                **{"data-pr-ext-enabled": "1", "aria-label": f"启用 {item.get('title') or ext_id}"},
            ),
            ui.tags.span(class_="ext-switch-track"),
            ui.tags.span("已启用" if enabled else "已停用", class_="ext-switch-text"),
            class_="ext-switch",
        )

        head = ui.div(
            ui.div(
                ui.div(
                    ui.tags.span(str(item.get("title") or ext_id), class_="ext-card-title"),
                    ui.tags.span(badge_text, class_=badge_cls),
                    class_="ext-card-title-row",
                ),
                ui.tags.p(str(item.get("description") or ""), class_="ext-card-desc"),
                class_="ext-card-meta",
            ),
            toggle_control,
            class_="ext-card-head",
        )

        tools_row = (
            ui.div(
                *[ui.tags.span(tool_name, class_="ext-tool-chip") for tool_name in tools],
                class_="ext-tools",
            )
            if tools
            else None
        )

        if fields:
            field_nodes: list[Any] = []
            for f in fields:
                fkey = str(f.get("key") or "")
                flabel = str(f.get("label") or fkey)
                is_secret = bool(f.get("secret", True))
                val = str(env_map.get(fkey) or "")
                placeholder = str(f.get("placeholder") or "")
                hint = str(f.get("hint") or "")
                input_el = ui.tags.input(
                    type="password" if is_secret else "text",
                    value=val,
                    placeholder=placeholder,
                    autocomplete="off",
                    spellcheck="false",
                    class_="form-control ext-field-input",
                    **{"data-pr-ext-env-key": fkey},
                )
                control = (
                    ui.div(
                        input_el,
                        ui.tags.button(
                            pr_icon("eye"),
                            type="button",
                            class_="wbtn wbtn-ghost ext-secret-toggle",
                            title="显示/隐藏密钥",
                            aria_label="显示或隐藏密钥",
                            aria_pressed="false",
                            **{"data-pr-ext-op": "toggle-secret"},
                        ),
                        class_="ext-secret-row",
                    )
                    if is_secret
                    else input_el
                )
                field_nodes.append(
                    settings_row(
                        flabel,
                        control,
                        description=hint or None,
                    )
                )
            body_el = ui.div(*field_nodes, class_="ext-fields")
        else:
            env_json_text = json.dumps(env_map, ensure_ascii=False, indent=2) if env_map else "{}"
            body_el = ui.div(
                settings_row(
                    "环境变量 JSON",
                    ui.tags.textarea(
                        env_json_text,
                        rows=3,
                        spellcheck="false",
                        class_="form-control ext-json-box",
                        placeholder='{"MY_API_KEY": "..."}',
                        **{"data-pr-ext-env-json": "1"},
                    ),
                    description=f"文件路径：{item.get('path') or ''}",
                ),
                class_="ext-fields",
            )

        footer = ui.div(
            ui.tags.button(
                localized("保存扩展配置", "Save extension", "儲存擴充設定"),
                type="button",
                class_="wbtn wbtn-primary",
                **{"data-pr-ext-op": "save"},
            ),
            class_="settings-card-actions",
        )

        cards.append(
            ui.div(
                head,
                tools_row,
                body_el,
                footer,
                class_="settings-card ext-card",
                **{"data-pr-ext-card": "1", "data-pr-ext-id": ext_id},
            )
        )

    dir_note = (
        ui.div(
            ui.tags.span("自定义扩展目录：", class_="ext-dir-label"),
            ui.tags.code(custom_dir, class_="settings-mono"),
            ui.tags.span("（放入 .ts / .js 文件后重新打开设置即可自动识别；修改后将在下一轮对话自动生效）", class_="ext-dir-hint"),
            class_="ext-dir-note",
        )
        if custom_dir
        else None
    )

    return ui.div(
        ui.div(
            ui.tags.h3(localized("扩展插件", "Extensions", "擴充外掛"), class_="settings-block-title mb-0"),
            dir_note,
            *cards,
            class_="settings-block",
        ),
        class_="settings-stack ext-list",
    )


# 通用页合并工作空间根目录、运行器与外观，保存提示单独更新以保留输入。
def build_settings(
    *,
    open: bool,
    runners: list[dict],
    runner_selected: str,
    runner_hint: str,
    platform_text: str,
    binary_name: str,
    section: str = "general",
    appearance: dict[str, str] | None = None,
    system_prompt: str = "",
    service_root_value: str = "",
    extensions: list[dict] | None = None,
    extensions_dir: str = "",
) -> Any:
    appearance = appearance or {}
    active = " active" if open else ""
    active_section = (
        section if section in {"general", "models", "extensions", "prompts"} else "general"
    )
    runner_options = {"": "自动（按当前系统）"}
    settings_select_width = "min(260px, 40vw)"
    for item in runners:
        suffix = "" if item["matches_host"] else " · 非本机平台"
        runner_options[item["id"]] = f"{item['label']}{suffix}"

    workspace_body = ui.div(
        ui.tags.h3(localized("工作空间", "Workspace", "工作空間"), class_="settings-block-title mb-0"),
        ui.div(
            settings_row(
                localized("服务根目录", "Service root", "服務根目錄"),
                ui.div(
                    ui.input_text(
                        "pr_service_root_input",
                        None,
                        value=service_root_value,
                        placeholder="输入本地目录路径或点击浏览选择",
                    ),
                    ui.tags.button(
                        pr_icon("folder2-open"),
                        localized("浏览…", "Browse…", "瀏覽…"),
                        type="button",
                        class_="wbtn wbtn-ghost settings-root-browse",
                        onclick="Shiny.setInputValue('pr_service_root_open', Math.random(), {priority: 'event'})",
                    ),
                    class_="settings-root-control",
                ),
                description=localized(
                    "侧栏「文件树」以此目录为根；「添加项目」仅限选择此目录及其子目录，不在该根目录内的已挂载项目将自动隐藏。",
                    "Root folder for the sidebar file tree. New projects are constrained inside this directory.",
                    "側欄「檔案樹」以此目錄為根；「新增專案」僅限此目錄及其子目錄，範圍外專案將自動隱藏。",
                ),
            ),
            class_="settings-card",
        ),
        class_="settings-block",
    )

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
                    width=settings_select_width,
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
                localized("侧栏位置", "Sidebar position", "側欄位置"),
                ui.input_select("pr_sidebar_position", None, choices={"left": "左侧", "right": "右侧"}, width=settings_select_width),
            ),
            settings_row(
                localized("界面语言", "Interface language", "介面語言"),
                ui.input_select(
                    "pr_workspace_language",
                    None,
                    choices={
                        "zh-Hans": "简体中文",
                        "en": "English",
                    },
                    selected=appearance.get("language", "zh-Hans"),
                    width=settings_select_width,
                ),
            ),
            settings_row(
                "信息密度",
                ui.input_select(
                    "pr_workspace_density",
                    None,
                    choices={"normal": "标准", "compact": "紧凑"},
                    selected=appearance.get("density"),
                    width=settings_select_width,
                ),
            ),
            settings_row(
                "对话字号",
                ui.input_select(
                    "pr_workspace_font",
                    None,
                    choices={"normal": "标准", "large": "加大"},
                    selected=appearance.get("font"),
                    width=settings_select_width,
                ),
            ),
            class_="settings-card",
        ),
        class_="settings-block",
    )
    general_body = ui.div(
        workspace_body,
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
                data_settings_tab=name,
            )
            for name, label in (
                ("general", localized("通用", "General", "通用")),
                ("models", localized("模型", "Models", "模型")),
                ("extensions", localized("扩展", "Extensions", "擴充")),
                ("prompts", localized("系统提示词", "System Prompt", "系統提示詞")),
            )
        ],
        class_="settings-rail",
    )

    extensions_body = extensions_section(extensions or [], extensions_dir)
    panes = [
        ui.div(body, class_="settings-pane", data_settings_page=name,
               **({"hidden": True} if name != active_section else {}))
        for name, body in (
            ("general", general_body),
            ("models", ui.output_ui("pr_settings_models")),
            ("extensions", extensions_body),
            ("prompts", prompts_body),
        )
    ]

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
                    class_="pr-dialog-close settings-sheet-close",
                    title="关闭",
                    aria_label="关闭",
                    onclick="Shiny.setInputValue('pr_cancel_settings', Math.random(), {priority: 'event'})",
                ),
                class_="settings-sheet-head",
            ),
            ui.div(
                rail,
                *panes,
                class_="settings-sheet-body",
            ),
            class_="settings-sheet",
        ),
        class_=f"pr-modal settings-panel{active}",
        data_pr_settings_section=active_section,
        onclick="if (event.target === this) Shiny.setInputValue('pr_cancel_settings', Math.random(), {priority: 'event'})",
    )


def build_branch_panel(state: dict[str, Any] | None) -> Any:
    """构建会话分支现代弹层，替代原生 Bootstrap ui.modal。"""
    if not isinstance(state, dict):
        return None
    sid = str(state.get("sid") or "")
    nodes = list(state.get("nodes") or [])
    depth: dict[str, int] = {}
    rows: list[Any] = []
    for node in nodes:
        nid = str(node.get("id") or "")
        parent = node.get("parent")
        depth[nid] = min(5, depth.get(parent, -1) + 1)
        role = str(node.get("role") or "")
        role_badge = "用户" if role == "user" else ("助手" if role == "assistant" else "节点")
        leaf_badge = (
            ui.span("当前末端", class_="branch-badge is-leaf")
            if node.get("leaf")
            else None
        )
        rows.append(
            ui.div(
                ui.div(
                    ui.span(role_badge, class_=f"branch-role is-{role or 'meta'}"),
                    leaf_badge,
                    ui.span(
                        str(node.get("text") or ""),
                        class_="branch-row-text",
                        title=str(node.get("text") or ""),
                    ),
                    class_="branch-row-main",
                ),
                ui.div(
                    ui.tags.button(
                        "从这里继续",
                        type="button",
                        class_="wbtn wbtn-ghost branch-act-btn",
                        onclick=f"Shiny.setInputValue('pr_branch_continue', {json.dumps(json.dumps([sid, nid, True]))}, {{priority: 'event'}})",
                    ),
                    ui.tags.button(
                        "编辑这条消息",
                        type="button",
                        class_="wbtn wbtn-ghost branch-act-btn",
                        onclick=f"Shiny.setInputValue('pr_branch_continue', {json.dumps(json.dumps([sid, nid, False]))}, {{priority: 'event'}})",
                    )
                    if role == "user"
                    else None,
                    class_="branch-row-actions",
                ),
                style=f"--branch-indent:{depth[nid]}",
                class_="branch-row",
            )
        )

    body = (
        ui.div(*rows, class_="branch-list pr-branch-list")
        if rows
        else ui.div("此会话暂无可分叉历史", class_="branch-empty")
    )
    return ui.div(
        ui.div(
            class_="pr-modal-backdrop",
            onclick="Shiny.setInputValue('pr_branch_close', Math.random(), {priority: 'event'})",
        ),
        ui.div(
            ui.div(
                ui.div(
                    pr_icon("diagram-3"),
                    ui.span("会话分支", class_="pr-dialog-title"),
                    class_="pr-dialog-title-wrap",
                ),
                ui.tags.button(
                    pr_icon("x-lg"),
                    type="button",
                    class_="pr-dialog-close",
                    title="关闭",
                    aria_label="关闭",
                    onclick="Shiny.setInputValue('pr_branch_close', Math.random(), {priority: 'event'})",
                ),
                class_="pr-dialog-head",
            ),
            ui.div(body, class_="branch-sheet-body"),
            class_="pr-modal-card branch-sheet",
        ),
        class_="pr-modal branch-panel active",
        role="dialog",
        **{"aria-modal": "true", "aria-label": "会话分支"},
    )


def build_skills_panel(
    *,
    open: bool,
    skills: list[Any],
    keyword: str = "",
    source_filter: str = "all",
) -> Any:
    """构建右侧视觉化技能管理抽屉：搜索、来源筛选、启停重命名注销、插入 $ 与查看文档。"""
    active = " active" if open else ""
    active_filter = source_filter if source_filter in {"all", "global", "project"} else "all"
    kw = str(keyword or "").strip().casefold()

    total = len(skills)
    enabled_total = sum(1 for item in skills if item.enabled)

    filtered: list[Any] = []
    for item in skills:
        is_project = str(item.source or "").startswith("project-")
        if active_filter == "project" and not is_project:
            continue
        if active_filter == "global" and is_project:
            continue
        if kw and not (
            kw in item.name.casefold()
            or kw in str(item.description or "").casefold()
            or kw in str(item.path or "").casefold()
        ):
            continue
        filtered.append(item)

    cards: list[Any] = []
    for item in filtered:
        next_enable = not item.enabled
        toggle_payload = json.dumps({"path": item.path, "enable": next_enable})
        insert_payload = json.dumps({"name": item.name, "path": item.path})
        open_payload = json.dumps({"path": item.path, "name": item.name})
        cards.append(
            ui.div(
                ui.div(
                    ui.tags.button(
                        ui.span(f"${item.name}", class_="skill-card-name"),
                        type="button",
                        class_="skill-card-title-btn",
                        title=f"查看 {item.name} 技能文档",
                        onclick=f"Shiny.setInputValue('pr_skill_open', {open_payload}, {{priority: 'event'}})",
                    ),
                    ui.span(item.source_label, class_="skill-source-badge"),
                    ui.tags.button(
                        ui.span(class_="skill-switch-thumb"),
                        type="button",
                        role="switch",
                        class_="skill-switch" + (" is-on" if item.enabled else ""),
                        **{
                            "aria-checked": "true" if item.enabled else "false",
                            "aria-label": f"{'临时注销' if item.enabled else '恢复启用'}技能 {item.name}",
                        },
                        title="点击临时注销（重命名为 .disabled，可随时恢复）"
                        if item.enabled
                        else "点击恢复启用（还原为原文件名）",
                        onclick=f"Shiny.setInputValue('pr_skill_toggle', {toggle_payload}, {{priority: 'event'}})",
                    ),
                    class_="skill-card-head",
                ),
                ui.div(
                    item.description or "暂无技能描述，可点击查看 SKILL.md",
                    class_="skill-card-desc",
                    title=item.description or item.path,
                ),
                ui.div(
                    ui.span(
                        "已启用" if item.enabled else "已注销",
                        class_="skill-state-pill" + (" is-enabled" if item.enabled else " is-disabled"),
                    ),
                    ui.div(
                        ui.tags.button(
                            pr_icon("terminal"),
                            ui.span("插入 $"),
                            type="button",
                            class_="wbtn wbtn-ghost skill-act-btn",
                            disabled=not item.enabled,
                            title="在输入框插入 $skill 引用" if item.enabled else "请先恢复启用该技能",
                            onclick=f"Shiny.setInputValue('pr_skill_insert', {insert_payload}, {{priority: 'event'}})",
                        ),
                        ui.tags.button(
                            pr_icon("file-earmark-text"),
                            ui.span("文档"),
                            type="button",
                            class_="wbtn wbtn-ghost skill-act-btn",
                            title=item.path,
                            onclick=f"Shiny.setInputValue('pr_skill_open', {open_payload}, {{priority: 'event'}})",
                        ),
                        class_="skill-card-actions",
                    ),
                    class_="skill-card-foot",
                ),
                class_="skill-card" + ("" if item.enabled else " is-disabled"),
            )
        )

    if not cards:
        empty_msg = (
            "没有匹配的技能"
            if (kw or active_filter != "all")
            else "未在项目 .pi/.agent/.agents/skills、工作台或 ~/.agents/skills 找到技能"
        )
        cards = [ui.div(empty_msg, class_="skills-empty")]

    filter_tabs = ui.div(
        *[
            ui.tags.button(
                label,
                type="button",
                class_="skills-filter-tab" + (" is-active" if key == active_filter else ""),
                onclick=f"Shiny.setInputValue('pr_skills_filter', {json.dumps(key)}, {{priority: 'event'}})",
            )
            for key, label in (("all", "全部"), ("global", "全局"), ("project", "项目"))
        ],
        class_="skills-filter-tabs",
    )

    return ui.div(
        ui.div(
            ui.div(
                pr_icon("lightning-charge"),
                ui.span("技能管理", class_="skills-panel-title"),
                ui.span(f"{enabled_total}/{total}", class_="skills-count-badge"),
                class_="skills-head-ident",
            ),
            ui.div(
                ui.tags.button(
                    pr_icon("arrow-clockwise"),
                    type="button",
                    class_="pr-dialog-close",
                    title="重新扫描并同步运行器技能",
                    aria_label="刷新技能列表",
                    onclick="Shiny.setInputValue('pr_skills_refresh', Math.random(), {priority: 'event'})",
                ),
                ui.tags.button(
                    pr_icon("x-lg"),
                    type="button",
                    class_="pr-dialog-close",
                    title="关闭技能面板",
                    aria_label="关闭技能面板",
                    onclick="Shiny.setInputValue('pr_skills_toggle', Math.random(), {priority: 'event'})",
                ),
                class_="skills-head-actions",
            ),
            class_="skills-head",
        ),
        ui.div(
            ui.input_text(
                "pr_skills_search",
                None,
                value=keyword,
                placeholder="筛选技能名称或描述…",
            ),
            filter_tabs,
            class_="skills-controls",
        ),
        ui.div(*cards, class_="skills-list"),
        class_=f"skills-panel{active}",
        aria_hidden="false" if open else "true",
    )


def build_skill_doc_panel(doc: dict[str, Any] | None) -> Any:
    """构建技能 SKILL.md 文档预览现代弹层。"""
    if not isinstance(doc, dict):
        return None
    name = str(doc.get("name") or "技能文档")
    path = str(doc.get("path") or "")
    source_label = str(doc.get("source_label") or "技能")
    enabled = bool(doc.get("enabled", True))
    content = str(doc.get("content") or "")
    rendered_html = _SKILL_MD.render(content)
    return ui.div(
        ui.div(
            class_="pr-modal-backdrop",
            onclick="Shiny.setInputValue('pr_skill_doc_close', Math.random(), {priority: 'event'})",
        ),
        ui.div(
            ui.div(
                ui.div(
                    pr_icon("lightning-charge"),
                    ui.span(f"${name}", class_="pr-dialog-title"),
                    ui.span(source_label, class_="skill-source-badge"),
                    ui.span(
                        "已启用" if enabled else "已注销",
                        class_="skill-state-pill" + (" is-enabled" if enabled else " is-disabled"),
                    ),
                    class_="pr-dialog-title-wrap",
                ),
                ui.tags.button(
                    pr_icon("x-lg"),
                    type="button",
                    class_="pr-dialog-close",
                    title="关闭",
                    aria_label="关闭",
                    onclick="Shiny.setInputValue('pr_skill_doc_close', Math.random(), {priority: 'event'})",
                ),
                class_="pr-dialog-head",
            ),
            ui.div(
                ui.tags.code(path, class_="skill-doc-path", title=path),
                ui.div(
                    ui.tags.button(
                        pr_icon("copy"),
                        ui.span("复制路径"),
                        type="button",
                        class_="wbtn wbtn-ghost skill-act-btn",
                        data_skill_doc_copy=path,
                    ),
                    ui.tags.button(
                        pr_icon("terminal"),
                        ui.span("插入 $"),
                        type="button",
                        class_="wbtn wbtn-ghost skill-act-btn",
                        disabled=not enabled,
                        onclick=f"Shiny.setInputValue('pr_skill_insert', {json.dumps({'name': name, 'path': path})}, {{priority: 'event'}})",
                    ),
                    class_="skill-doc-meta-actions",
                ),
                class_="skill-doc-meta-bar",
            ),
            ui.div(
                ui.div(ui.HTML(rendered_html), class_="pr-ft-markdown"),
                class_="skill-doc-body",
            ),
            class_="pr-modal-card skill-doc-sheet",
        ),
        class_="pr-modal skill-doc-panel active",
        role="dialog",
        **{"aria-modal": "true", "aria-label": f"技能文档：{name}"},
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
                title="添加附件（支持粘贴截图 / 拖拽文件）",
                onclick=(
                    "var f=document.querySelector('#pr_chat_attachments[type=file], "
                    "#pr_chat_attachments input[type=file]'); if(f) f.click();"
                ),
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

    side_mode_bar = ui.div(
        ui.tags.button(
            pr_icon("chat-dots"),
            localized("对话", "Chat", "對話"),
            id="pr_side_tab_chat",
            type="button",
            class_="pr-side-mode-btn is-active",
            data_pr_side_mode="chat",
            aria_pressed="true",
        ),
        ui.tags.button(
            pr_icon("folder2-open"),
            localized("文件树", "Files", "檔案樹"),
            id="pr_side_tab_files",
            type="button",
            class_="pr-side-mode-btn",
            data_pr_side_mode="files",
            aria_pressed="false",
        ),
        class_="pr-side-mode-bar",
        role="tablist",
        aria_label="侧栏视图切换",
    )

    chat_side_pane = ui.div(
        sidebar_toolbar(),
        sidebar_head(),
        ui.output_ui("pr_sidebar_threads"),
        class_="pr-side-pane pr-side-pane-chat",
        data_pr_side_pane="chat",
    )

    file_tree_side_pane = ui.div(
        ui.div(
            ui.output_ui("pr_ft_root_bar"),
            ui.div(
                ui.input_text("pr_ft_kw", None, placeholder="过滤文件或文件夹…"),
                class_="pr-ft-search",
            ),
            class_="pr-ft-toolbar",
        ),
        ui.div(
            ui.output_ui("pr_ft_tree"),
            class_="pr-ft-scroll vtree",
        ),
        class_="pr-side-pane pr-side-pane-files",
        data_pr_side_pane="files",
        hidden=True,
    )

    ft_context_menu = ui.div(
        ui.tags.button(
            pr_icon("copy"),
            ui.span("复制路径", class_="pr-ft-ctx-label"),
            ui.span("绝对路径", class_="pr-ft-ctx-hint"),
            type="button",
            class_="pr-ft-ctx-item",
            data_pr_ft_ctx_op="copy_abs",
        ),
        id="pr-ft-context-menu",
        class_="pr-ft-context-menu",
        role="menu",
        hidden=True,
    )

    img_context_menu = ui.div(
        ui.tags.button(
            pr_icon("copy"),
            ui.span("复制图片", class_="pr-ft-ctx-label"),
            type="button",
            class_="pr-ft-ctx-item",
            data_pr_img_ctx_op="copy",
        ),
        ui.tags.button(
            pr_icon("eye"),
            ui.span("查看预览", class_="pr-ft-ctx-label"),
            type="button",
            class_="pr-ft-ctx-item",
            data_pr_img_ctx_op="preview",
        ),
        id="pr-img-context-menu",
        class_="pr-ft-context-menu pr-img-context-menu",
        role="menu",
        hidden=True,
    )

    thread_context_menu = ui.div(
        ui.tags.button(
            pr_icon("pencil"),
            ui.span("重命名", class_="pr-ft-ctx-label"),
            ui.span("双击 / F2", class_="pr-ft-ctx-hint"),
            type="button",
            class_="pr-ft-ctx-item",
            data_pr_thread_ctx_op="rename",
            data_ctx_scope="active",
        ),
        ui.tags.button(
            pr_icon("git"),
            ui.span("分叉线程", class_="pr-ft-ctx-label"),
            type="button",
            class_="pr-ft-ctx-item",
            data_pr_thread_ctx_op="fork",
            data_ctx_scope="active",
        ),
        ui.tags.button(
            pr_icon("arrow-counterclockwise"),
            ui.span("恢复到项目", class_="pr-ft-ctx-label"),
            type="button",
            class_="pr-ft-ctx-item",
            data_pr_thread_ctx_op="unarchive",
            data_ctx_scope="archived",
        ),
        ui.div(class_="pr-ctx-sep", role="separator"),
        ui.tags.button(
            pr_icon("box-arrow-down"),
            ui.span("导出 Markdown", class_="pr-ft-ctx-label"),
            type="button",
            class_="pr-ft-ctx-item",
            data_pr_thread_ctx_op="export",
            data_ctx_scope="both",
        ),
        ui.tags.button(
            pr_icon("filetype-json"),
            ui.span("导出 JSON", class_="pr-ft-ctx-label"),
            type="button",
            class_="pr-ft-ctx-item",
            data_pr_thread_ctx_op="export_json",
            data_ctx_scope="both",
        ),
        ui.tags.button(
            pr_icon("copy"),
            ui.span("复制会话路径", class_="pr-ft-ctx-label"),
            type="button",
            class_="pr-ft-ctx-item",
            data_pr_thread_ctx_op="copy_path",
            data_ctx_scope="both",
        ),
        ui.div(class_="pr-ctx-sep", role="separator"),
        ui.tags.button(
            pr_icon("archive"),
            ui.span("归档线程", class_="pr-ft-ctx-label"),
            type="button",
            class_="pr-ft-ctx-item is-danger",
            data_pr_thread_ctx_op="archive",
            data_ctx_scope="active",
        ),
        ui.tags.button(
            pr_icon("trash3"),
            ui.span("彻底删除", class_="pr-ft-ctx-label"),
            type="button",
            class_="pr-ft-ctx-item is-danger",
            data_pr_thread_ctx_op="delete",
            data_ctx_scope="archived",
        ),
        id="pr-thread-context-menu",
        class_="pr-ft-context-menu pr-thread-context-menu",
        role="menu",
        hidden=True,
    )

    confirm_modal = ui.div(
        ui.div(class_="pr-modal-backdrop", **{"data-pr-confirm-cancel": "1"}),
        ui.div(
            ui.div(
                ui.span("确认删除会话", id="pr-confirm-title", class_="pr-dialog-title"),
                ui.tags.button(
                    pr_icon("x-lg"),
                    type="button",
                    class_="pr-dialog-close",
                    title="关闭",
                    aria_label="关闭",
                    **{"data-pr-confirm-cancel": "1"},
                ),
                class_="pr-dialog-head",
            ),
            ui.div(
                ui.p("", id="pr-confirm-desc", class_="pr-confirm-desc"),
                class_="pr-confirm-body",
            ),
            ui.div(
                ui.tags.button(
                    "取消",
                    type="button",
                    class_="wbtn wbtn-ghost",
                    **{"data-pr-confirm-cancel": "1"},
                ),
                ui.tags.button(
                    "确认删除",
                    id="pr-confirm-ok",
                    type="button",
                    class_="wbtn wbtn-danger-solid",
                ),
                class_="pr-confirm-foot",
            ),
            class_="pr-modal-card pr-confirm-sheet",
        ),
        id="pr-confirm-modal",
        class_="pr-modal confirm-panel",
        hidden=True,
        role="dialog",
        **{"aria-modal": "true", "aria-labelledby": "pr-confirm-title"},
    )

    lightbox = ui.div(
        ui.div(
            ui.div(
                ui.span("图片预览", class_="pr-lightbox-title"),
                ui.tags.button(
                    pr_icon("copy"),
                    ui.span("复制图片"),
                    type="button",
                    class_="pr-lightbox-action",
                    data_pr_lightbox_copy="1",
                    title="复制图片到剪贴板",
                ),
                ui.tags.button(
                    pr_icon("x-lg"),
                    type="button",
                    class_="pr-dialog-close pr-lightbox-close",
                    title="关闭预览",
                    aria_label="关闭预览",
                ),
                class_="pr-lightbox-head",
            ),
            ui.div(
                ui.tags.img(class_="pr-lightbox-img", alt="图片预览", src=""),
                class_="pr-lightbox-body",
            ),
            class_="pr-lightbox-dialog",
        ),
        id="pr-lightbox",
        class_="pr-lightbox",
        hidden=True,
        role="dialog",
        **{"aria-modal": "true", "aria-label": "图片预览"},
    )

    shell = ui.div(
        ui.div(id="pr_drawer_backdrop", class_="pr-drawer-backdrop", aria_hidden="true"),
        ui.tags.aside(
            side_mode_bar,
            chat_side_pane,
            file_tree_side_pane,
            ui.div(
                ui.tags.button(
                    pr_icon("gear"),
                    localized("设置", "Settings", "設定"),
                    id="pr_toggle_settings",
                    type="button",
                    class_="side-tool pr-footer-settings-btn",
                    onclick="Shiny.setInputValue('pr_toggle_settings', Math.random(), {priority: 'event'})",
                ),
                class_="pr-sidebar-footer",
            ),
            class_="pr-sidebar",
        ),
        ui.div(
            id="pr_side_grip",
            role="separator",
            tabindex="0",
            aria_orientation="vertical",
            aria_label="调整或折叠侧栏",
            title="拖动调整侧栏宽度，向左拖到底自动折叠",
        ),
        ui.tags.main(
            ui.tags.section(
                ui.output_ui("pr_workspace_files"),
                id="pr_file_reader_pane",
                class_="pr-file-reader",
                hidden=True,
            ),
            ui.div(
                id="pr_split_handle",
                class_="pr-split-handle",
                role="separator",
                aria_orientation="vertical",
                title="拖动调节阅读器与对话宽度",
                hidden=True,
            ),
            ui.div(
                ui.card(
                    ui.card_header(
                        ui.div(
                            ui.tags.button("☰", type="button", id="pr_side_show", class_="chat-head-action", title="展开侧栏", aria_label="展开侧栏"),
                            ui.output_ui("pr_chat_title"),
                            class_="chat-head",
                        ),
                        ui.div(
                            ui.output_ui("pr_skills_head_btn"),
                            ui.tags.button(
                                pr_icon("diagram-3"),
                                type="button",
                                class_="chat-head-action",
                                title="会话分支：切换或从历史节点继续",
                                aria_label="会话分支",
                                onclick="Shiny.setInputValue('pr_branch_open', Math.random(), {priority: 'event'})",
                            ),
                            class_="chat-head-tools",
                        ),
                    ),
                    ui.card_body(
                        ui.div(
                            ui.tags.div(
                                id="pr_chat_renderer_host", class_="nb-chat-host"
                            ),
                            ui.tags.div(
                                "选择一个会话，或在项目目录内点击 + 新建会话",
                                id="pr_chat_renderer_placeholder",
                                class_="nb-chat-placeholder",
                            ),
                            class_="nb-chat-stage",
                        ),
                        ui.div(
                            ui.div(
                                ui.div(
                                    id="pr-workbench-completions",
                                    hidden=True,
                                    class_="workbench-completions",
                                ),
                                ui.output_ui("pr_attachment_preview"),
                                ui.input_submit_textarea(
                                    "pr_chat_draft",
                                    None,
                                    placeholder="输入任务；/ 查看命令，@ 引用文件，$ 提及技能…",
                                    rows=3,
                                    width="100%",
                                    submit_key="enter",
                                    button=send_button,
                                    toolbar=compose_toolbar,
                                ),
                                class_="chat-compose-card",
                            ),
                            ui.div(id="pr-workbench-queue", role="status"),
                            class_="chat-compose-shell",
                        ),
                    ),
                    class_="chat-card",
                ),
                ui.output_ui("pr_skills_panel"),
                lightbox,
                class_="chat-workspace",
            ),
            class_="pr-main",
        ),
        ft_context_menu,
        img_context_menu,
        thread_context_menu,
        confirm_modal,
        class_="pr-shell",
        data_side_mode="chat",
        data_dock="left",
        data_sidebar_state="expanded",
    )

    return ui.page_fillable(
        ui.busy_indicators.use(pulse=False),
        ui.div(
            _panel_dependency(),
            catalog_seed,
            shell,
            ui.output_ui("pr_settings_panel"),
            ui.output_ui("pr_project_picker"),
            ui.output_ui("pr_branch_panel"),
            ui.output_ui("pr_skill_doc_panel"),
            class_="pr-root",
        ),
        height="100dvh",
        padding=0,
        title="Pi Rust",
        fillable_mobile=True,
    )
