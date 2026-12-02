"""呈现层：页面骨架、侧栏、设置面板、输入区、系统对话框。

只有两个出口：
    build_app_ui(...)       整页结构
    build_*_panel(state)    各分区，参数即数据，不读响应式

这里不做任何业务判断，也不直接碰磁盘与进程。
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from shiny import ui

from .config import THINKING_LEVELS, project_groups
from .kernel import ASSET_DIR
from .transcript import ChatRuntime, ThreadMeta

TITLE = "选择项目目录"


# ── 资源与控件 ────────────────────────────────────────────────────────────────


def localized(text: str, english: str, traditional: str) -> Any:
    return ui.span(
        text,
        data_language_en=english,
        data_language_hant=traditional,
        data_language_hans=text,
    )


def read_asset(filename: str) -> str:
    return (ASSET_DIR / filename).read_text(encoding="utf-8")


def choices(values: list[str], empty_label: str | None = None) -> dict[str, str]:
    return {
        v: (empty_label if v == "" and empty_label is not None else v) for v in values
    }


def action_button(input_id: str, label: Any, class_name: str = "nb-modal-btn") -> Any:
    return ui.tags.button(
        label,
        type="button",
        class_=class_name,
        onclick=f"Shiny.setInputValue('{input_id}', Math.random(), {{priority: 'event'}})",
    )


def wrap_desc(text: str, width: int = 20) -> str:
    raw = str(text or "")
    return "\n".join(raw[i : i + width] for i in range(0, len(raw), width))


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

    def row_action(name: str, icon: str, title: str) -> Any:
        return ui.tags.button(
            ui.tags.i(class_=icon),
            type="button",
            class_=f"thread-row-action thread-row-action-{name}",
            title=title,
            onclick=(
                "event.stopPropagation();"
                f"Shiny.setInputValue('thread_action', {{sid: '{item.sid}', action: '{name}'}}, {{priority: 'event'}})"
            ),
        )

    return ui.div(
        ui.div(
            ui.div(
                ui.tags.img(
                    src="pi-rust-logo.svg",
                    alt="",
                    aria_hidden="true",
                    class_="thread-provider-icon",
                    title="Pi Rust",
                ),
                ui.tags.span(item.title, class_="thread-title-text"),
                class_="thread-title",
            ),
            class_="thread-main",
            onclick=f"Shiny.setInputValue('thread_select', '{item.sid}', {{priority: 'event'}})",
        ),
        ui.div(
            *(
                (
                    row_action("unarchive", "bi bi-arrow-counterclockwise", "恢复到项目"),
                    row_action("export", "bi bi-box-arrow-down", "导出 Markdown"),
                    row_action("export_json", "bi bi-filetype-json", "导出结构化会话"),
                )
                if archived
                else (
                    row_action("rename", "bi bi-pencil", "重命名"),
                    row_action("fork", "bi bi-git", "从末尾分叉"),
                    row_action("export", "bi bi-box-arrow-down", "导出 Markdown"),
                    row_action("export_json", "bi bi-filetype-json", "导出结构化会话"),
                    row_action("archive", "bi bi-archive", "归档"),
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


def sidebar_head() -> Any:
    return ui.div(
        localized("项目", "Projects", "專案"),
        ui.div(
            ui.tags.button(
                ui.tags.i(class_="bi bi-arrow-clockwise"),
                type="button",
                class_="side-head-action",
                title="刷新会话",
                onclick="Shiny.setInputValue('refresh_threads', Math.random(), {priority: 'event'})",
            ),
            ui.tags.button(
                ui.tags.i(class_="bi bi-plus-lg"),
                type="button",
                class_="side-head-action",
                title="添加项目",
                onclick="Shiny.setInputValue('project_add_open', Math.random(), {priority: 'event'})",
            ),
            class_="side-head-actions",
        ),
        class_="side-head",
    )


def project_section(
    entry: dict,
    items: list[ThreadMeta],
    active_sid: str,
    runtime: ChatRuntime,
    *,
    collapsed: bool,
    expanded: bool,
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
                    onclick="Shiny.setInputValue('toggle_project_threads_more', Math.random(), {priority: 'event'})",
                )
            )
    toggle = f"Shiny.setInputValue('toggle_project', {json.dumps(entry['path'])}, {{priority: 'event'}})"
    return ui.div(
        ui.div(
            ui.tags.button(
                ui.tags.i(
                    class_="bi bi-chevron-down" if is_open else "bi bi-chevron-right"
                ),
                type="button",
                class_="project-caret",
                onclick=toggle,
            ),
            ui.tags.button(
                ui.span("📂", class_="folder-icon"),
                ui.span(entry["name"], class_="folder-name"),
                ui.span(str(len(items)), class_="folder-count"),
                type="button",
                class_="project-name-btn",
                title=entry["path"],
                onclick=toggle,
            ),
            ui.div(
                ui.tags.button(
                    ui.tags.i(class_="bi bi-plus-lg"),
                    type="button",
                    class_="project-action",
                    title="在此项目新建会话",
                    onclick=(
                        "Shiny.setInputValue('new_thread', "
                        f"{{cwd: {json.dumps(entry['path'])}}}, {{priority: 'event'}})"
                    ),
                ),
                ui.tags.button(
                    ui.tags.i(class_="bi bi-three-dots"),
                    type="button",
                    class_="project-action",
                    title="项目名称与顺序",
                    aria_label="项目名称与顺序",
                    onclick=f"Shiny.setInputValue('project_edit', {json.dumps(entry['path'])}, {{priority: 'event'}})",
                ),
                ui.tags.button(
                    ui.tags.i(class_="bi bi-x-lg"),
                    type="button",
                    class_="project-action is-danger",
                    title="从列表移除（不删除磁盘文件）",
                    onclick=(
                        "Shiny.setInputValue('project_remove', "
                        f"{json.dumps(entry['path'])}, {{priority: 'event'}})"
                    ),
                ),
                class_="project-actions",
            ),
            class_="folder-row",
        ),
        ui.div(*rows, class_="thread-list") if rows else None,
        class_="side-section project-section",
        data_project_path=entry["path"],
        draggable="true",
    )


def empty_projects() -> Any:
    return ui.div(
        ui.div("还没有项目", class_="side-empty-title"),
        ui.div("添加一个目录作为项目，会话按项目归类", class_="side-empty-desc"),
        ui.tags.button(
            ui.tags.i(class_="bi bi-folder-plus"),
            ui.span("添加项目"),
            type="button",
            class_="side-empty-btn",
            onclick="Shiny.setInputValue('project_add_open', Math.random(), {priority: 'event'})",
        ),
        class_="side-empty",
    )


def sidebar_skeleton() -> Any:
    return ui.div(
        sidebar_head(),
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
    scope: str = "active",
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
    for group_name, entries in project_groups(list(mounted.values())) if scope != "archived" else []:
        rows = [
            project_section(
                entry,
                buckets.get(str(Path(entry["path"]).resolve()).casefold(), []),
                active_sid,
                runtime,
                collapsed=entry["path"] in collapsed,
                expanded=expanded,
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
        if match(item) and str(Path(item.cwd).resolve()).casefold() in mounted
    ]
    if archived_visible:
        sections.append(
            ui.div(
                ui.div(
                    ui.span(f"已归档（{len(archived_visible)}）", class_="side-section-title"),
                    ui.span("悬停行可恢复", class_="side-section-hint"),
                    class_="side-section-head",
                ),
                ui.div(
                    *thread_rows(
                        archived_visible, active_sid, runtime, placeholder=False, archived=True
                    ),
                    class_="thread-list",
                ),
                class_="side-section",
            )
        )

    return ui.div(
        sidebar_head(),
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
        onclick=f"Shiny.setInputValue('search_jump', {payload}, {{priority: 'event'}})",
    )


def picker_row(entry: dict) -> Any:
    return ui.div(
        ui.tags.i(class_="bi bi-folder2", **{"aria-hidden": "true"}),
        ui.span(str(entry.get("name") or "")),
        class_="picker-row",
        title=str(entry.get("path") or ""),
        onclick=(
            "Shiny.setInputValue('picker_enter', "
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
            ui.tags.i(class_="bi bi-arrow-up"),
            type="button",
            class_="picker-icon-btn",
            title="上一级",
            onclick="Shiny.setInputValue('picker_up', Math.random(), {priority: 'event'})",
        )
        if parent or (os.name == "nt" and path)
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
                    ui.tags.i(class_="bi bi-x-lg"),
                    type="button",
                    class_="picker-icon-btn",
                    title="关闭",
                    onclick="Shiny.setInputValue('picker_close', Math.random(), {priority: 'event'})",
                ),
                class_="picker-head",
            ),
            ui.div(
                up_button,
                ui.input_text(
                    "picker_path",
                    None,
                    value=path,
                    placeholder="输入路径后回车或点「前往」",
                ),
                ui.tags.button(
                    localized("前往", "Go", "前往"),
                    type="button",
                    class_="picker-go",
                    onclick="Shiny.setInputValue('picker_go', Math.random(), {priority: 'event'})",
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
                ui.input_text("picker_new_name", None, placeholder="新文件夹名"),
                ui.tags.button(
                    ui.tags.i(class_="bi bi-folder-plus"),
                    type="button",
                    class_="picker-icon-btn",
                    title="在当前位置新建",
                    onclick="Shiny.setInputValue('picker_mkdir', Math.random(), {priority: 'event'})",
                ),
                class_="picker-mkdir",
            ),
            (ui.div(error, class_="picker-error") if error else None),
            ui.div(
                ui.tags.span(path, class_="picker-current"),
                ui.tags.button(
                    "取消",
                    type="button",
                    class_="nb-modal-btn",
                    onclick="Shiny.setInputValue('picker_close', Math.random(), {priority: 'event'})",
                ),
                ui.tags.button(
                    localized("选择此目录", "Select folder", "選擇此資料夾"),
                    type="button",
                    class_="nb-modal-btn nb-modal-btn-primary",
                    onclick="Shiny.setInputValue('picker_confirm', Math.random(), {priority: 'event'})",
                ),
                class_="picker-footer",
            ),
            class_="picker-sheet",
            onclick="event.stopPropagation()",
        ),
        class_=f"nb-modal picker-panel{active}",
        onclick="Shiny.setInputValue('picker_close', Math.random(), {priority: 'event'})",
    )


def build_search_panel(*, open: bool, scope: str = "active") -> Any:
    active = " active" if open else ""
    return ui.div(
        ui.input_text("thread_search", None, placeholder="搜索标题与正文"),
        ui.input_select(
            "search_scope",
            None,
            choices={"active": "进行中", "all": "含已归档", "archived": "仅已归档"},
            selected=scope,
        ),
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


def provider_cards(providers: dict) -> Any:
    cards = []
    for name, config_of in providers.items():
        models_of = config_of.get("models") or []
        chips = [str(m.get("id") or "") for m in models_of][:6]
        extra = len(models_of) - len(chips)
        has_key = bool(str(config_of.get("apiKey") or "").strip())
        cards.append(
            ui.div(
                ui.div(
                    ui.div(
                        ui.span(
                            class_="provider-dot" + ("" if has_key else " is-muted")
                        ),
                        ui.span(name, class_="provider-name"),
                        class_="provider-title",
                    ),
                    ui.div(
                        ui.tags.button(
                            ui.tags.i(class_="bi bi-pencil"),
                            type="button",
                            class_="provider-action",
                            title="编辑",
                            onclick=(
                                "Shiny.setInputValue('provider_action', "
                                f"{{name: '{name}', action: 'edit'}}, {{priority: 'event'}})"
                            ),
                        ),
                        ui.tags.button(
                            ui.tags.i(class_="bi bi-clipboard"),
                            type="button",
                            class_="provider-action",
                            title="复制地址",
                            onclick=(
                                "Shiny.setInputValue('provider_action', "
                                f"{{name: '{name}', action: 'copy'}}, {{priority: 'event'}})"
                            ),
                        ),
                        ui.tags.button(
                            ui.tags.i(class_="bi bi-trash3"),
                            type="button",
                            class_="provider-action is-danger",
                            title="删除",
                            onclick=(
                                "Shiny.setInputValue('provider_action', "
                                f"{{name: '{name}', action: 'delete'}}, {{priority: 'event'}})"
                            ),
                        ),
                        class_="provider-actions",
                    ),
                    class_="provider-head",
                ),
                ui.div(
                    ui.span(str(config_of.get("baseUrl") or ""), class_="provider-url"),
                    ui.span(" · ", class_="provider-sep"),
                    ui.span(str(config_of.get("api") or ""), class_="provider-api"),
                    ui.span(f" · {len(models_of)} 个模型", class_="provider-count"),
                    class_="provider-meta",
                ),
                ui.div(
                    *[ui.span(chip, class_="provider-chip") for chip in chips if chip],
                    (
                        ui.span(f"+{extra}", class_="provider-chip is-more")
                        if extra > 0
                        else None
                    ),
                    class_="provider-chips",
                )
                if chips
                else None,
                class_="provider-card",
            )
        )
    return ui.div(
        ui.div(
            ui.div(f"模型服务商（{len(providers)}）", class_="settings-block-title"),
            ui.tags.button(
                ui.tags.i(class_="bi bi-plus-lg"),
                ui.tags.span("添加服务商"),
                type="button",
                class_="settings-add-btn",
                onclick="Shiny.setInputValue('provider_new', Math.random(), {priority: 'event'})",
            ),
            class_="settings-block-head",
        ),
        ui.div(
            ui.div(
                "服务商独立保存，密钥只存在本机。新会话使用最近一次的模型与思考等级。",
                class_="settings-block-desc",
            ),
            *cards,
            ui.div("还没有配置服务商", class_="settings-empty") if not cards else None,
            class_="provider-list",
        ),
    )


def provider_form(selected: str, draft: dict) -> Any:
    draft_models = draft.get("models") or [{"id": "模型标识"}]
    return ui.div(
        settings_row(
            "标识",
            None,
            description="仅字母、数字、点、下划线、短横线",
            children=ui.input_text(
                "provider_id", None, value=selected, placeholder="例如 my-gateway"
            ),
        ),
        ui.div(
            ui.div(
                settings_row(
                    "协议",
                    ui.input_select(
                        "provider_api",
                        None,
                        choices=[
                            "openai-completions",
                            "openai-responses",
                            "anthropic-messages",
                        ],
                        selected=str(draft.get("api") or "openai-completions"),
                    ),
                ),
                class_="settings-col",
            ),
            ui.div(
                settings_row(
                    "密钥",
                    None,
                    description="留空保留原密钥",
                    children=ui.input_password(
                        "provider_key", None, placeholder="sk-..."
                    ),
                ),
                class_="settings-col",
            ),
            class_="settings-grid-2",
        ),
        settings_row(
            "服务地址",
            None,
            description="HTTP 地址会被明文传输",
            children=ui.input_text(
                "provider_url",
                None,
                value=str(draft.get("baseUrl") or ""),
                placeholder="https://api.example.com/v1",
            ),
        ),
        settings_row(
            "模型定义",
            None,
            description='JSON 数组，例如 [{"id": "gpt-5", "contextWindow": 200000}]',
            children=ui.input_text_area(
                "provider_models",
                None,
                value=json.dumps(draft_models, ensure_ascii=False, indent=2),
                rows=10,
            ),
        ),
        ui.div(
            ui.tags.button(
                ui.tags.i(class_="bi bi-arrow-left"),
                ui.tags.span("返回列表"),
                type="button",
                class_="settings-link-btn",
                onclick="Shiny.setInputValue('provider_cancel', Math.random(), {priority: 'event'})",
            ),
            action_button(
                "save_provider", "保存服务商", "nb-modal-btn nb-modal-btn-primary"
            ),
            class_="settings-card-footer",
        ),
        class_="settings-card",
    )


def build_settings(
    *,
    open: bool,
    providers: dict,
    runners: list[dict],
    runner_selected: str,
    runner_hint: str,
    platform_text: str,
    binary_name: str,
    provider_selected: str,
    provider_mode: str,
    status: str,
    section: str = "runner",
    appearance: dict[str, str] | None = None,
    model_options: dict[str, str] | None = None,
    disabled: frozenset[str] = frozenset(),
) -> Any:
    appearance = appearance or {}
    model_options = model_options or {}
    active = " active" if open else ""
    runner_options = {"": "自动（按当前系统）"}
    for item in runners:
        suffix = "" if item["matches_host"] else " · 非本机平台"
        runner_options[item["id"]] = f"{item['label']}{suffix}"

    runner_state = (
        ui.span("不可用", class_="settings-pill is-bad")
        if runner_hint
        else ui.span("就绪", class_="settings-pill is-ok")
    )
    if provider_mode == "browse":
        provider_card = provider_cards(providers)
    else:
        provider_card = provider_form(
            provider_selected, providers.get(provider_selected, {})
        )

    sections = [
        ("runner", localized("运行器", "Runtime", "執行器")),
        ("models", localized("模型", "Models", "模型")),
        ("appearance", localized("外观", "Appearance", "外觀")),
    ]
    active_section = section if section in {name for name, _ in sections} else "runner"
    rail = ui.div(
        *[
            ui.tags.button(
                label,
                type="button",
                class_="settings-rail-item"
                + (" is-active" if name == active_section else ""),
                onclick=(
                    "Shiny.setInputValue('settings_section', "
                    f"'{name}', {{priority: 'event'}})"
                ),
            )
            for name, label in sections
        ],
        class_="settings-rail",
    )

    if active_section == "runner":
        pane = ui.div(
            ui.div(localized("运行器", "Runtime", "執行器"), class_="settings-block-title"),
            ui.div(
                settings_row(
                    "当前平台",
                    ui.span(platform_text, class_="settings-mono"),
                    description="决定「自动」时加载哪个可执行文件",
                ),
                settings_row(
                    "运行器",
                    ui.input_select(
                        "settings_runner",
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
            ui.div(
                action_button("save_defaults", "保存运行器", "nb-modal-btn nb-modal-btn-primary"),
                class_="settings-actions",
            ),
            class_="settings-block",
        )
    elif active_section == "models":
        # 模型区 = 服务商卡片 + 现有的「输入区可选模型」（内容保持不变）
        pane = ui.div(
            provider_card,
            ui.div(
                ui.div(
                    localized("输入区可选模型", "Composer models", "輸入區可選模型"),
                    class_="settings-block-title",
                ),
                ui.div(
                    settings_row(
                        "启用的模型",
                        None,
                        description="只影响输入区的模型选择器，不影响已保存的服务商",
                        children=ui.input_selectize(
                            "enabled_models",
                            None,
                            choices=model_options,
                            selected=[key for key in model_options if key not in disabled],
                            multiple=True,
                        ),
                    ),
                    settings_row(
                        "连通性检查",
                        ui.input_selectize("test_model_key", None, choices=model_options),
                        description="向所选服务商发一条极短的试用请求",
                    ),
                    class_="settings-card",
                ),
                ui.div(
                    ui.tags.button(
                        "发送试用请求",
                        type="button",
                        class_="nb-modal-btn",
                        onclick="Shiny.setInputValue('test_model', Math.random(), {priority: 'event'})",
                    ),
                    action_button(
                        "save_model_visibility", "保存可选模型", "nb-modal-btn nb-modal-btn-primary"
                    ),
                    class_="settings-actions",
                ),
                class_="settings-block",
            ),
        )
    else:
        pane = ui.div(
            ui.div(localized("外观", "Appearance", "外觀"), class_="settings-block-title"),
            ui.div(
                settings_row(
                    localized("界面语言", "Interface language", "介面語言"),
                    ui.input_select(
                        "workspace_language",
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
                        "workspace_density",
                        None,
                        choices={"normal": "标准", "compact": "紧凑"},
                        selected=appearance.get("density"),
                    ),
                ),
                settings_row(
                    "对话字号",
                    ui.input_select(
                        "workspace_font",
                        None,
                        choices={"normal": "标准", "large": "加大"},
                        selected=appearance.get("font"),
                    ),
                ),
                class_="settings-card",
            ),
            ui.div(
                action_button("save_appearance", "保存外观", "nb-modal-btn nb-modal-btn-primary"),
                class_="settings-actions",
            ),
            class_="settings-block",
        )

    return ui.div(
        ui.div(
            ui.div(
                ui.div(localized("设置", "Settings", "設定"), class_="settings-sheet-title"),
                ui.tags.button(
                    ui.tags.i(class_="bi bi-x-lg"),
                    type="button",
                    class_="settings-sheet-close",
                    onclick="Shiny.setInputValue('cancel_settings', Math.random(), {priority: 'event'})",
                ),
                class_="settings-sheet-head",
            ),
            ui.div(rail, ui.div(pane, class_="settings-pane"), class_="settings-sheet-body"),
            ui.div(
                ui.tags.span(status, class_="settings-status"),
                action_button("cancel_settings", "关闭"),
                class_="settings-sheet-footer",
            ),
            class_="settings-sheet",
            onclick="event.stopPropagation()",
        ),
        class_=f"nb-modal settings-panel{active}",
        onclick="Shiny.setInputValue('cancel_settings', Math.random(), {priority: 'event'})",
    )


# ── 整页 ──────────────────────────────────────────────────────────────────────


def build_head_content(catalog: list[dict]) -> Any:
    return ui.head_content(
        ui.tags.link(rel="icon", href="pi-rust-logo.svg", type="image/svg+xml"),
        ui.tags.link(
            rel="stylesheet",
            href="https://cdn.jsdelivr.net/npm/bootstrap-icons@1.11.3/font/bootstrap-icons.min.css",
        ),
        ui.tags.style(read_asset("chat.css")),
        ui.tags.style(read_asset("app.css")),
        ui.tags.style(read_asset("settings.css")),
        ui.tags.style(read_asset("workspace.css")),
        ui.tags.script(read_asset("marked.min.js")),
        ui.tags.script(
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
            id="model-catalog-data",
        ),
        ui.tags.script(src="chat_renderer.js"),
        ui.tags.script(read_asset("workspace.js")),
        ui.tags.script(src="app.js"),
    )


def build_app_ui(
    *,
    catalog: list[dict],
    model_choices: dict[str, str],
    default_model: str,
    default_effort: str,
) -> Any:
    send_button = ui.tags.button(
        ui.tags.i(class_="bi bi-send"),
        {"aria-label": "发送"},
        id="chat_compose_action",
        type="button",
        class_="btn btn-primary nb-send-btn",
        title="发送",
    )

    compose_toolbar = ui.div(
        ui.div(
            ui.input_file("chat_attachments", None, multiple=True, button_label="附件"),
            ui.tags.button(
                ui.tags.i(class_="bi bi-paperclip"),
                type="button",
                class_="agent-attach-btn",
                title="添加附件",
                onclick="var f=document.querySelector('#chat_attachments input[type=file]'); if(f) f.click();",
            ),
            class_="agent-attachment-pick",
        ),
        ui.div(
            ui.div(
                ui.input_select(
                    "model",
                    None,
                    choices=model_choices or {"": "（没有可用模型）"},
                    selected=default_model,
                ),
                class_="model-select-hidden",
            ),
            ui.tags.button(
                ui.tags.span("选择模型", class_="model-picker-label"),
                ui.tags.i(class_="bi bi-chevron-expand", **{"aria-hidden": "true"}),
                type="button",
                class_="model-picker-btn",
                id="model-picker-btn",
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
                    ui.div(class_="model-list", id="model-list", role="listbox"),
                    class_="model-picker-pop",
                    id="model-picker-pop",
                    hidden=True,
                ),
                class_="model-picker",
            ),
            class_="agent-config-select model-config",
        ),
        ui.div(
            ui.input_select(
                "effort",
                None,
                choices=choices(list(THINKING_LEVELS)),
                selected=default_effort,
            ),
            class_="agent-config-select thinking-config",
        ),
        ui.tags.span("", class_="compose-context"),
        class_="compose-toolbar",
    )

    return ui.page_fillable(
        build_head_content(catalog),
        ui.div(
            ui.tags.aside(
                ui.input_action_button(
                    "new_thread",
                    localized("+ 新会话", "+ New session", "+ 新對話"),
                    class_="side-action",
                ),
                ui.tags.button(
                    ui.tags.i(class_="bi bi-search"),
                    localized("搜索", "Search", "搜尋"),
                    id="toggle_search",
                    type="button",
                    class_="side-action side-action-icon side-action-search",
                    onclick="Shiny.setInputValue('toggle_search', Math.random(), {priority: 'event'})",
                ),
                ui.output_ui("search_panel"),
                ui.output_ui("sidebar_threads"),
                ui.output_ui("sidebar_status"),
                ui.div(
                    ui.tags.button(
                        ui.tags.i(class_="bi bi-gear"),
                        localized("设置", "Settings", "設定"),
                        id="toggle_settings",
                        type="button",
                        class_="side-action side-action-icon side-action-settings",
                        onclick="Shiny.setInputValue('toggle_settings', Math.random(), {priority: 'event'})",
                    ),
                    ui.div(
                        ui.tags.button(
                            ui.tags.i(class_="bi bi-folder2-open"),
                            type="button",
                            class_="side-refresh-btn",
                            title="项目文件",
                            aria_label="项目文件",
                            onclick="Shiny.setInputValue('workspace_open', Math.random(), {priority: 'event'})",
                        ),
                        ui.tags.button(
                            ui.tags.i(class_="bi bi-arrow-clockwise"),
                            {"aria-label": "刷新会话"},
                            id="refresh_threads",
                            type="button",
                            class_="side-refresh-btn",
                            title="刷新会话",
                            onclick="Shiny.setInputValue('refresh_threads', Math.random(), {priority: 'event'})",
                        ),
                        class_="side-footer-actions",
                    ),
                    class_="sidebar-footer",
                ),
                class_="sidebar",
            ),
            ui.tags.main(
                ui.div(
                    ui.card(
                        ui.card_header(
                            ui.div(
                                ui.output_ui("chat_title"),
                                ui.tags.button(
                                    ui.tags.i(class_="bi bi-diagram-3"),
                                    type="button",
                                    class_="chat-head-action",
                                    title="会话分支：切换或从历史节点继续",
                                    aria_label="会话分支",
                                    onclick="Shiny.setInputValue('branch_open', Math.random(), {priority: 'event'})",
                                ),
                                class_="chat-head",
                            ),
                        ),
                        ui.card_body(
                            ui.div(
                                ui.tags.div(
                                    id="chat_renderer_host", class_="nb-chat-host"
                                ),
                                ui.tags.div(
                                    "选择一个会话，或点击「新会话」",
                                    id="chat_renderer_placeholder",
                                    class_="nb-chat-placeholder",
                                ),
                                class_="nb-chat-stage",
                            ),
                            ui.div(
                                ui.input_submit_textarea(
                                    "chat_draft",
                                    None,
                                    placeholder="输入任务；输入 / 查看命令与技能…",
                                    rows=3,
                                    width="100%",
                                    submit_key="enter",
                                    button=send_button,
                                    toolbar=compose_toolbar,
                                ),
                                ui.div(
                                    id="workbench-completions",
                                    hidden=True,
                                    class_="workbench-completions",
                                ),
                                ui.div(id="workbench-queue", role="status"),
                                ui.output_ui("attachment_preview"),
                                class_="chat-compose-shell",
                            ),
                        ),
                        class_="chat-card",
                    ),
                    class_="chat-workspace",
                ),
                class_="main",
            ),
            ui.output_ui("settings_panel"),
            ui.output_ui("project_picker"),
            class_="app-shell",
        ),
        height="100dvh",
        padding=0,
        title="Pi Rust",
        fillable_mobile=True,
    )


# ── 系统目录选择器 ────────────────────────────────────────────────────────────
# Windows 走 IFileOpenDialog（资源管理器同款「选择文件夹」），macOS 走 osascript，
# Linux 走 zenity / kdialog / yad；都不可用时回落到 tkinter。
# 对话框在独立子进程里跑，不阻塞 Shiny 的事件循环。


def _run(cmd: list[str], timeout: float = 600.0) -> str:
    try:
        done = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if done.returncode != 0:
        return ""
    return done.stdout.strip()


def _windows_pick(title: str) -> str:
    import ctypes
    from ctypes import POINTER, byref, c_ubyte, c_ulong, c_ushort, c_void_p, c_wchar_p
    from ctypes.wintypes import HWND

    ole32 = ctypes.windll.ole32

    class GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", c_ulong),
            ("Data2", c_ushort),
            ("Data3", c_ushort),
            ("Data4", c_ubyte * 8),
        ]

    def guid(text: str) -> GUID:
        out = GUID()
        if ole32.CLSIDFromString(c_wchar_p(text), byref(out)) != 0:
            raise OSError("GUID 解析失败")
        return out

    clsid_dialog = guid("{DC1C5A9C-E88A-4dde-A5A1-60F82A20AEF7}")
    iid_dialog = guid("{d57c7288-d4ad-4768-be02-9d969532d960}")

    fos_pickfolders = 0x20
    fos_forcefilesystem = 0x40
    fos_pathmustexist = 0x800
    sign_filesyspath = 0x80058000
    clsctx_inproc = 1

    def method(ptr, index, restype, *argtypes):
        table = ctypes.cast(ptr, POINTER(POINTER(c_void_p)))[0]
        proto = ctypes.WINFUNCTYPE(restype, c_void_p, *argtypes)
        return proto(table[index])

    if ole32.CoInitializeEx(None, 2) < 0:  # COINIT_APARTMENTTHREADED
        raise OSError("COM 初始化失败")
    dialog = c_void_p()
    item = c_void_p()
    display = c_wchar_p()
    try:
        if (
            ole32.CoCreateInstance(
                byref(clsid_dialog),
                None,
                clsctx_inproc,
                byref(iid_dialog),
                byref(dialog),
            )
            != 0
        ):
            raise OSError("无法创建目录对话框")
        options = c_ulong()
        method(dialog, 10, ctypes.c_long, POINTER(c_ulong))(dialog, byref(options))
        method(dialog, 9, ctypes.c_long, c_ulong)(
            dialog,
            options.value | fos_pickfolders | fos_forcefilesystem | fos_pathmustexist,
        )
        method(dialog, 17, ctypes.c_long, c_wchar_p)(dialog, title)
        if method(dialog, 3, ctypes.c_long, HWND)(dialog, None) != 0:
            return ""  # 用户取消
        if (
            method(dialog, 20, ctypes.c_long, POINTER(c_void_p))(dialog, byref(item))
            != 0
        ):
            return ""
        method(item, 5, ctypes.c_long, c_ulong, POINTER(c_wchar_p))(
            item, sign_filesyspath, byref(display)
        )
        path = str(display.value or "").strip()
        if display:
            ole32.CoTaskMemFree(display)
        return path
    finally:
        for ptr in (item, dialog):
            if ptr and ptr.value:
                with contextlib.suppress(OSError):
                    method(ptr, 2, ctypes.c_ulong)(ptr)  # Release
        ole32.CoUninitialize()


def _mac_pick(title: str) -> str:
    script = f'POSIX path of (choose folder with prompt "{title}")'
    return _run(["osascript", "-e", script])


def _linux_pick(title: str) -> str:
    if shutil.which("zenity"):
        out = _run(["zenity", "--file-selection", "--directory", f"--title={title}"])
        if out:
            return out
    if shutil.which("kdialog"):
        out = _run(
            [
                "kdialog",
                "--getexistingdirectory",
                os.path.expanduser("~"),
                "--title",
                title,
            ]
        )
        if out:
            return out
    if shutil.which("yad"):
        return _run(["yad", "--file", "--directory", f"--title={title}"])
    return ""


def _tk_pick(title: str) -> str:
    code = (
        "import tkinter as tk\n"
        "from tkinter import filedialog\n"
        "root = tk.Tk(); root.withdraw(); root.attributes('-topmost', True)\n"
        f"print(filedialog.askdirectory(title={title!r}) or '')\n"
    )
    return _run([sys.executable, "-B", "-c", code])


def _native(title: str) -> str:
    if sys.platform.startswith("win"):
        return _windows_pick(title)
    if sys.platform == "darwin":
        return _mac_pick(title)
    return _linux_pick(title)


def pick_directory(title: str = TITLE) -> str | None:
    """弹系统对话框；用户取消或环境不支持时返回 None。"""
    path = ""
    try:
        path = _native(title)
    except (OSError, RuntimeError):
        path = ""
    if not path:
        try:
            path = _tk_pick(title)
        except (OSError, RuntimeError):
            path = ""
    path = str(path or "").strip()
    if not path:
        return None
    candidate = Path(path)
    return str(candidate) if candidate.is_dir() else None


def picker_available() -> bool:
    if sys.platform.startswith("win") or sys.platform == "darwin":
        return True
    return bool(
        shutil.which("zenity") or shutil.which("kdialog") or shutil.which("yad")
    )
