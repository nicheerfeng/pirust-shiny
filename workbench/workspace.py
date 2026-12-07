"""服务根目录文件树、左侧文件阅读/编辑面板、会话分支与输入补全的交互入口。"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any

from markdown_it import MarkdownIt
from shiny import reactive, render, ui

from . import data
from .agent import PROVIDER, native_thread_id, provider_sid
from .config import projects
from .icons import pr_icon
from .kernel import active_service_root
from .project_files import (
    completions,
    project_path,
    read_preview_payload,
    read_raw_text,
    safe_tree_path,
    tree_nodes,
    write_raw_text,
)
from .skills import list_skills, local_command_catalog
from .state import Workbench
from .ui import build_branch_panel

_REFERENCE = re.compile(r"#\[([0-9a-f-]{36})\]")
_MARKDOWN = MarkdownIt("commonmark", {"html": False}).disable("image")
_CODE_EXTS = {
    ".py",
    ".js",
    ".ts",
    ".tsx",
    ".jsx",
    ".css",
    ".html",
    ".htm",
    ".sql",
    ".json",
    ".jsonl",
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".cfg",
    ".sh",
    ".bat",
    ".ps1",
    ".xml",
}
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg"}


def mounted_root(path: str) -> Path:
    root = Path(path).resolve(strict=True)
    if not any(root == Path(row["path"]).resolve() for row in projects()):
        raise ValueError("请先在侧栏挂载该项目")
    return root


def expand_references(text: str) -> str:
    references = list(dict.fromkeys(_REFERENCE.findall(text)))
    if len(references) > 3:
        raise ValueError("一次最多引用三个会话")
    sections = []
    for identity in references:
        thread = data.get(identity)
        mounted_root(thread.cwd)
        excerpt = data.reference_text(thread)
        if excerpt:
            sections.append(f"会话：{thread.title}\n{excerpt}")
    return text + (
        "\n\n以下是用户引用的会话摘录：\n\n" + "\n\n".join(sections) if sections else ""
    )


def event_button(label: Any, event: str, value: Any = "open", **attributes: Any) -> Any:
    return ui.tags.button(
        label,
        type="button",
        **attributes,
        onclick=f"Shiny.setInputValue({json.dumps(event)}, {json.dumps(value)}, {{priority: 'event'}})",
    )


def _file_icon_name(ext: str) -> str:
    low = ext.lower()
    if low in _IMAGE_EXTS:
        return "file-earmark-image"
    if low in _CODE_EXTS:
        return "file-earmark-code"
    if low in {".md", ".markdown", ".txt", ".log", ".csv", ".tsv", ".docx", ".pdf"}:
        return "file-earmark-text"
    return "file-earmark"


def register(wb: Workbench) -> None:
    input, output, session = wb.input, wb.output, wb.session
    ft_expanded = reactive.value[frozenset[str]](frozenset())
    ft_selected = reactive.value("")
    ft_editing = reactive.value(False)
    failures = (OSError, ValueError, RuntimeError)

    @reactive.extended_task
    async def search_ft_nodes(
        root_path: str, expanded_paths: set[str], keyword: str
    ) -> list[dict[str, Any]]:
        await asyncio.sleep(0.18)
        return await asyncio.to_thread(tree_nodes, Path(root_path), expanded_paths, keyword)

    @reactive.effect
    def _watch_ft_search() -> None:
        wb.ft_revision.get()
        keyword = str(wb.input_value("pr_ft_kw") or "").strip()
        expanded_paths = set(ft_expanded.get())
        search_ft_nodes.cancel()
        if keyword:
            search_ft_nodes(str(active_service_root()), expanded_paths, keyword)

    session.on_ended(search_ft_nodes.cancel)

    @reactive.effect
    @reactive.event(input.pr_side_mode)
    def _sync_side_mode() -> None:
        mode = str(input.pr_side_mode() or "chat")
        if mode in {"chat", "files"}:
            wb.side_mode.set(mode)

    @reactive.effect
    @reactive.event(input.pr_ft_refresh)
    def _ft_refresh() -> None:
        wb.notify("已刷新文件树")
        wb.touch_file_tree()

    @reactive.effect
    @reactive.event(input.pr_ft_collapse)
    def _ft_collapse() -> None:
        ft_expanded.set(frozenset())
        ft_editing.set(False)
        wb.notify("已全部折叠")

    @reactive.effect
    @reactive.event(input.pr_ft_toggle)
    def _ft_toggle() -> None:
        rel = str(input.pr_ft_toggle() or "").strip()
        if not rel:
            return
        cur = set(ft_expanded.get())
        if rel in cur:
            cur = {
                item for item in cur if item != rel and not item.startswith(rel + "/")
            }
        else:
            cur.add(rel)
        ft_expanded.set(frozenset(cur))

    @reactive.effect
    @reactive.event(input.pr_ft_open)
    def _ft_open() -> None:
        rel = str(input.pr_ft_open() or "").strip()
        if not rel:
            return
        root = active_service_root()
        target = safe_tree_path(root, rel)
        if target is None or not target.is_file():
            wb.notify("文件不存在或不在可浏览范围内")
            return
        ft_selected.set(rel)
        ft_editing.set(False)

    @reactive.effect
    @reactive.event(input.pr_workspace_written)
    async def open_written_file() -> None:
        raw = str(input.pr_workspace_written() or "").strip()
        if not raw:
            return
        root = active_service_root()
        candidate = Path(raw)
        if not candidate.is_absolute():
            candidate = Path(str(wb.read(wb.project_cwd) or root)) / candidate
        try:
            resolved = candidate.resolve(strict=True)
            rel = resolved.relative_to(root).as_posix()
            safe = project_path(root, rel)
        except (ValueError, OSError):
            wb.notify("该文件不在当前服务根目录内，无法在左侧文件树中打开")
            return
        if not safe.is_file():
            return
        parents: set[str] = set(ft_expanded.get())
        parent_parts = Path(rel).parent.parts
        acc = ""
        for part in parent_parts:
            if not part or part == ".":
                continue
            acc = f"{acc}/{part}" if acc else part
            parents.add(acc)
        ft_expanded.set(frozenset(parents))
        ft_selected.set(rel)
        ft_editing.set(False)
        wb.side_mode.set("files")
        await session.send_custom_message("pr_side_mode_set", {"mode": "files"})

    @reactive.effect
    @reactive.event(input.pr_ft_copied)
    def _ft_copied() -> None:
        path_text = str(input.pr_ft_copied() or "").strip()
        if path_text:
            wb.notify(f"已复制路径：{path_text}", duration=2.4)

    @reactive.effect
    @reactive.event(input.pr_ft_edit)
    def _ft_edit_enter() -> None:
        rel = ft_selected.get()
        if not rel:
            return
        ft_editing.set(True)

    @reactive.effect
    @reactive.event(input.pr_ft_edit_cancel)
    def _ft_edit_cancel() -> None:
        ft_editing.set(False)

    @reactive.effect
    @reactive.event(input.pr_ft_save_payload)
    async def _ft_save() -> None:
        payload = input.pr_ft_save_payload()
        if not isinstance(payload, dict):
            return
        rel = str(payload.get("rel") or ft_selected.get() or "").strip()
        content = str(payload.get("content") or "")
        if not rel:
            return
        root = active_service_root()
        try:
            if not ft_editing.get() or rel != ft_selected.get() or str(root) != payload.get("root"):
                raise ValueError("编辑目标已改变，未保存")
            await asyncio.to_thread(write_raw_text, root, rel, content, str(payload.get("version") or ""))
        except failures as error:
            wb.notify(f"保存失败：{error}")
            return
        ft_editing.set(False)
        wb.notify(f"已保存：{Path(rel).name}")
        wb.touch_file_tree()

    def download_name() -> str:
        return Path(ft_selected.get()).name or "file"

    @render.download(filename=download_name)
    def pr_workspace_download() -> str:
        root = active_service_root()
        relative = ft_selected.get()
        if not relative:
            raise ValueError("请先选择文件")
        path = project_path(root, relative)
        if not path.is_file():
            raise ValueError("请选择普通文件")
        return str(path)

    @output(suspend_when_hidden=False)
    @render.ui
    def pr_ft_root_bar() -> Any:
        wb.ft_revision.get()
        root = active_service_root()
        return ui.div(
            ui.div(
                pr_icon("folder2-open"),
                ui.span(root.name or str(root), class_="pr-ft-root-name"),
                class_="pr-ft-root-ident",
                title=f"服务根目录：{root}",
            ),
            ui.div(
                ui.tags.button(
                    pr_icon("arrow-clockwise"),
                    type="button",
                    class_="side-tool side-tool-icon",
                    title="刷新文件树",
                    aria_label="刷新文件树",
                    onclick="Shiny.setInputValue('pr_ft_refresh', Math.random(), {priority: 'event'})",
                ),
                ui.tags.button(
                    pr_icon("arrows-collapse"),
                    type="button",
                    class_="side-tool side-tool-icon",
                    title="全部折叠",
                    aria_label="全部折叠",
                    onclick="Shiny.setInputValue('pr_ft_collapse', Math.random(), {priority: 'event'})",
                ),
                class_="pr-ft-head-actions",
            ),
            class_="pr-ft-root-bar",
        )

    @output(suspend_when_hidden=False)
    @render.ui
    def pr_ft_tree() -> Any:
        wb.ft_revision.get()
        root = active_service_root()
        kw = str(wb.input_value("pr_ft_kw") or "").strip()
        expanded_set = set(ft_expanded.get())
        nodes = (
            search_ft_nodes.result()
            if kw
            else tree_nodes(root, expanded_set, "")
        )
        with reactive.isolate():
            active = ft_selected.get()
        rows: list[Any] = []
        for node in nodes:
            pad = 8 + int(node["depth"]) * 14
            if node["is_dir"]:
                caret_icon = "chevron-down" if node["expanded"] else "chevron-right"
                folder_icon = "folder2-open" if node["expanded"] else "folder2"
                rows.append(
                    ui.div(
                        ui.span(pr_icon(caret_icon), class_="vt-caret"),
                        ui.span(pr_icon(folder_icon), class_="vt-ic is-dir"),
                        ui.span(node["name"], class_="vt-name"),
                        class_="vt-row vt-dir",
                        style=f"padding-left:{pad}px;",
                        title=node["abs"],
                        **{
                            "data-rel": node["rel"],
                            "data-abs-path": node["abs"],
                            "data-dir": "1",
                        },
                    )
                )
            else:
                cls = "vt-row vt-file" + (" active" if node["rel"] == active else "")
                rows.append(
                    ui.div(
                        ui.span(class_="vt-caret"),
                        ui.span(pr_icon(_file_icon_name(node["ext"])), class_="vt-ic"),
                        ui.span(node["name"], class_="vt-name"),
                        ui.span(node["size"], class_="vt-size"),
                        class_=cls,
                        style=f"padding-left:{pad}px;",
                        title=node["abs"],
                        **{
                            "data-rel": node["rel"],
                            "data-abs-path": node["abs"],
                            "data-dir": "0",
                        },
                    )
                )
        if not rows:
            rows = [
                ui.div(
                    "无匹配文件" if kw else "当前目录为空",
                    class_="pr-ft-empty-tree",
                )
            ]
        return ui.TagList(*rows)

    @output(suspend_when_hidden=False)
    @render.ui
    def pr_workspace_files() -> Any:
        wb.ft_revision.get()
        root = active_service_root()
        current_rel = ft_selected.get()

        if not current_rel:
            return ui.div(
                ui.div(
                    ui.div(
                        pr_icon("file-earmark-text"),
                        ui.span("文件阅读", class_="pr-ft-reader-title"),
                        ui.span("未选择文件", class_="pr-ft-meta"),
                        class_="pr-ft-reader-ident",
                        title=f"当前服务根目录：{root}",
                    ),
                    class_="pr-ft-reader-head",
                ),
                ui.div(
                    ui.div(
                        ui.div(pr_icon("file-earmark-text"), class_="pr-ft-empty-icon"),
                        ui.div("点击左侧文件树中的文件开始阅读", class_="pr-ft-empty-title"),
                        ui.div(
                            f"当前服务根目录：{root.name or root}；支持 Markdown、代码、JSON/JSONL、DOCX、图片与 PDF，文本支持在线编辑，右键条目可复制绝对路径。",
                            class_="pr-ft-empty-desc",
                        ),
                        class_="pr-ft-empty-card",
                    ),
                    class_="pr-ft-reader-empty",
                ),
                class_="pr-ft-reader-shell",
            )

        if ft_editing.get():
            try:
                raw_content, version = read_raw_text(root, current_rel)
            except failures as error:
                return ui.div(
                    ui.div(
                        ui.div(
                            pr_icon("file-earmark-text"),
                            ui.span("文件阅读", class_="pr-ft-reader-title"),
                            ui.span("读取失败", class_="pr-ft-meta"),
                            class_="pr-ft-reader-ident",
                        ),
                        class_="pr-ft-reader-head",
                    ),
                    ui.div(
                        ui.div(f"无法进入编辑模式：{error}", class_="pr-ft-empty-title"),
                        class_="pr-ft-reader-empty",
                    ),
                    class_="pr-ft-reader-shell",
                )
            return ui.div(
                ui.div(
                    ui.div(
                        pr_icon("pencil"),
                        ui.span("文件阅读", class_="pr-ft-reader-title"),
                        ui.tags.code(current_rel, class_="pr-ft-crumb"),
                        ui.span("编辑中 · Ctrl+S 保存", class_="pr-ft-meta"),
                        class_="pr-ft-reader-ident",
                    ),
                    ui.div(
                        ui.tags.button(
                            pr_icon("floppy"),
                            "保存",
                            type="button",
                            class_="pr-reader-btn pr-reader-btn-primary",
                            data_pr_ft_save="",
                        ),
                        event_button(
                            "取消",
                            "pr_ft_edit_cancel",
                            "cancel",
                            class_="pr-reader-btn",
                        ),
                        class_="pr-ft-reader-actions",
                    ),
                    class_="pr-ft-reader-head",
                ),
                ui.div(
                    ui.tags.textarea(
                        raw_content,
                        id="pr_ft_edit_text",
                        class_="form-control pr-ft-editor",
                        spellcheck="false",
                        data_ft_rel=current_rel,
                        data_ft_version=version,
                        data_ft_root=str(root),
                    ),
                    class_="pr-ft-reader-body is-editing",
                ),
                class_="pr-ft-reader-shell",
            )

        try:
            payload = read_preview_payload(root, current_rel)
        except failures as error:
            return ui.div(
                ui.div(
                    ui.div(
                        pr_icon("file-earmark-text"),
                        ui.span("文件阅读", class_="pr-ft-reader-title"),
                        ui.span("读取失败", class_="pr-ft-meta"),
                        class_="pr-ft-reader-ident",
                    ),
                    class_="pr-ft-reader-head",
                ),
                ui.div(
                    ui.div(f"无法读取文件：{error}", class_="pr-ft-empty-title"),
                    class_="pr-ft-reader-empty",
                ),
                class_="pr-ft-reader-shell",
            )

        kind = str(payload.get("kind") or "text")
        text = str(payload.get("text") or "")
        info = str(payload.get("info") or "")
        abs_path = str(payload.get("abs_path") or "")

        if kind == "image":
            body = ui.div(
                ui.tags.img(src=str(payload.get("url") or ""), alt=current_rel, class_="pr-ft-image"),
                class_="pr-ft-media",
            )
        elif kind == "pdf":
            body = ui.tags.iframe(
                src=str(payload.get("url") or ""),
                sandbox="",
                title=current_rel,
                class_="pr-ft-pdf",
            )
        elif kind == "audio":
            body = ui.div(
                ui.tags.audio(src=str(payload.get("url") or ""), controls=True, preload="none"),
                class_="pr-ft-media",
            )
        elif kind == "markdown":
            body = ui.div(ui.HTML(_MARKDOWN.render(text)), class_="pr-ft-markdown")
        elif kind == "binary":
            body = ui.div(text, class_="pr-ft-empty-desc")
        else:
            body = ui.tags.pre(text, class_="pr-ft-pre")

        trunc_banner = (
            ui.div("内容超过单次预览上限，已截断显示；可点击「下载」查看完整文件。", class_="pr-ft-trunc-note")
            if payload.get("truncated")
            else None
        )

        return ui.div(
            ui.div(
                ui.div(
                    pr_icon(_file_icon_name(str(payload.get("ext") or ""))),
                    ui.span("文件阅读", class_="pr-ft-reader-title"),
                    ui.tags.code(current_rel, class_="pr-ft-crumb", title=abs_path),
                    ui.span(info, class_="pr-ft-meta") if info else None,
                    class_="pr-ft-reader-ident",
                ),
                ui.div(
                    ui.tags.button(
                        pr_icon("pencil"),
                        "编辑",
                        type="button",
                        class_="pr-reader-btn",
                        onclick="Shiny.setInputValue('pr_ft_edit', Math.random(), {priority: 'event'})",
                    )
                    if payload.get("editable")
                    else None,
                    ui.download_link(
                        "pr_workspace_download",
                        "下载",
                        class_="pr-reader-btn pr-reader-link",
                    ),
                    class_="pr-ft-reader-actions",
                ),
                class_="pr-ft-reader-head",
            ),
            trunc_banner,
            ui.div(body, class_="pr-ft-reader-body"),
            class_="pr-ft-reader-shell",
        )

    @reactive.effect
    @reactive.event(input.pr_branch_open)
    async def open_branches() -> None:
        sid = str(wb.read(wb.active_sid) or "")
        if not sid or sid.startswith("draft:"):
            wb.notify("先打开一个有历史的会话，再查看分支")
            return
        try:
            thread = data.get(native_thread_id(sid))
            mounted_root(thread.cwd)
            nodes = await asyncio.to_thread(data.branch_nodes, thread)
        except failures as error:
            wb.notify(str(error))
            return
        wb.branch_panel.set({"sid": sid, "nodes": nodes})

    @reactive.effect
    @reactive.event(input.pr_branch_close)
    def close_branches() -> None:
        wb.branch_panel.set(None)

    @output
    @render.ui
    def pr_branch_panel() -> Any:
        return build_branch_panel(wb.branch_panel.get())

    @reactive.effect
    @reactive.event(input.pr_branch_continue)
    async def continue_branch() -> None:
        try:
            sid, entry, through = json.loads(str(input.pr_branch_continue()))
            if wb.runtime.is_generating(sid):
                raise ValueError("请等当前回合结束")
            source = data.get(native_thread_id(sid))
            mounted_root(source.cwd)
            branch, draft = await asyncio.to_thread(
                data.fork, source, entry, through=through
            )
            wb.refresh_threads()
            wb.branch_panel.set(None)
            await wb.activate(provider_sid(PROVIDER, branch.id))
            if draft:
                await session.send_custom_message(
                    "pr_insert", {"text": draft, "replace": True}
                )
        except (OSError, ValueError, TypeError, RuntimeError) as error:
            wb.notify(f"分叉失败：{error}")

    @reactive.effect
    @reactive.event(input.pr_completion_query)
    async def complete() -> None:
        payload = input.pr_completion_query()
        if not isinstance(payload, dict):
            return
        token = str(payload.get("token") or "")[:240]
        prefix = token[1:].casefold()
        items: list[dict[str, str]] = []
        try:
            if token.startswith("@"):
                base = mounted_root(str(wb.read(wb.project_cwd)))
                items = await asyncio.to_thread(completions, base, token[1:])
            elif token.startswith("#"):
                rows = wb.read(wb.thread_list)
                mounted = {Path(row["path"]).resolve() for row in projects()}
                items = [
                    {"label": row.title, "value": f"#[{native_thread_id(row.sid)}]"}
                    for row in rows
                    if row.cwd
                    and Path(row.cwd).resolve() in mounted
                    and not row.sid.startswith("draft:")
                    and prefix in row.title.casefold()
                ][:12]
            elif token.startswith("/"):
                cwd = str(wb.read(wb.project_cwd) or "")
                service = wb.pool.get(wb.read(wb.active_sid))
                commands = (
                    await service.commands()
                    if service is not None
                    else await asyncio.to_thread(local_command_catalog, cwd)
                )
                scored: list[tuple[int, dict[str, str]]] = []
                for command in commands:
                    name = str(command.get("name") or "").strip()
                    if not name:
                        continue
                    skill_name = str(command.get("skillName") or "").strip()
                    desc = str(command.get("description") or "").strip()
                    source = str(command.get("source") or "command").strip()
                    group = str(command.get("group") or "命令").strip()
                    path = str(command.get("path") or "").strip()
                    low_name = name.casefold()
                    low_skill = skill_name.casefold()
                    low_desc = desc.casefold()
                    if not prefix or low_name.startswith(prefix) or (low_skill and low_skill.startswith(prefix)):
                        rank = 0
                    elif prefix in low_name or (low_skill and prefix in low_skill) or prefix in low_desc:
                        rank = 1
                    else:
                        continue
                    scored.append(
                        (
                            rank,
                            {
                                "label": f"/{name}",
                                "value": f"/{name}",
                                "description": desc,
                                "group": group,
                                "source": source,
                                "skillName": skill_name,
                                "path": path,
                            },
                        )
                    )
                scored.sort(key=lambda pair: (pair[0], pair[1]["label"].lower()))
                items = [pair[1] for pair in scored[:24]]
            elif token.startswith("$"):
                cwd = str(wb.read(wb.project_cwd) or "")
                skills = await asyncio.to_thread(list_skills, cwd)
                scored_skills: list[tuple[int, dict[str, str]]] = []
                for skill in skills:
                    if not skill.enabled:
                        continue
                    low_name = skill.name.casefold()
                    low_desc = skill.description.casefold()
                    if not prefix or low_name.startswith(prefix):
                        rank = 0
                    elif prefix in low_name or prefix in low_desc:
                        rank = 1
                    else:
                        continue
                    scored_skills.append(
                        (
                            rank,
                            {
                                "label": f"${skill.name}",
                                "value": f"${skill.name}",
                                "description": skill.description or f"{skill.source_label}技能",
                                "group": skill.source_label,
                                "source": "skill",
                                "skillName": skill.name,
                                "path": skill.path,
                            },
                        )
                    )
                scored_skills.sort(key=lambda pair: (pair[0], pair[1]["label"].lower()))
                items = [pair[1] for pair in scored_skills[:24]]
        except failures:
            items = []
        await session.send_custom_message(
            "pr_completions",
            {"sequence": payload.get("sequence"), "items": items},
        )
