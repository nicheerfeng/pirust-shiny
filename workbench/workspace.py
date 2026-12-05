"""项目文件、会话分支与输入补全的交互入口。"""

from __future__ import annotations

import asyncio
import json
import re
import subprocess
from pathlib import Path
from typing import Any

from markdown_it import MarkdownIt
from shiny import reactive, render, ui

from . import data
from .agent import PROVIDER, native_thread_id, provider_sid
from .config import projects
from .project_files import children, completions, git_view, preview, project_path
from .state import Workbench

_REFERENCE = re.compile(r"#\[([0-9a-f-]{36})\]")
_MARKDOWN = MarkdownIt("commonmark", {"html": False}).disable("image")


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


def event_button(label: str, event: str, value: str = "open", **attributes: Any) -> Any:
    return ui.tags.button(
        label,
        type="button",
        **attributes,
        onclick=f"Shiny.setInputValue({json.dumps(event)}, {json.dumps(value)}, {{priority: 'event'}})",
    )


def register(wb: Workbench) -> None:
    input, session = wb.input, wb.session
    root = reactive.value[Path | None](None)
    folder = reactive.value("")
    files = reactive.value[list[tuple[str, bool]]]([])
    selected = reactive.value("")
    opened = reactive.value[list[str]]([])
    content = reactive.value[tuple[str, str]](("text", "请选择文件"))
    failures = (OSError, ValueError, RuntimeError, subprocess.SubprocessError)

    async def navigate(base: Path, relative: str) -> None:
        items = await asyncio.to_thread(children, base, relative)
        folder.set(relative)
        files.set(items)

    async def show_workspace(written: str = "") -> None:
        relative = ""
        result = ("text", "请选择文件")
        try:
            base = mounted_root(str(wb.read(wb.project_cwd)))
            if written:
                path = Path(written)
                relative = (
                    path.relative_to(base).as_posix()
                    if path.is_absolute()
                    else path.as_posix()
                )
                result = await asyncio.to_thread(preview, base, relative)
            parent = Path(relative).parent.as_posix()
            await navigate(base, "" if parent == "." else parent)
        except failures as error:
            wb.list_status.set(str(error))
            return
        root.set(base)
        opened.set([relative] if relative else [])
        selected.set(relative)
        content.set(result)
        ui.modal_show(
            ui.modal(
                ui.output_ui("pr_workspace_files"),
                title=f"项目文件 · {base.name or base}",
                size="xl",
                easy_close=True,
                footer=ui.modal_button("关闭"),
            ),
            session=session,
        )

    @reactive.effect
    @reactive.event(input.pr_workspace_open)
    async def open_workspace() -> None:
        await show_workspace()

    @reactive.effect
    @reactive.event(input.pr_workspace_written)
    async def open_written_file() -> None:
        await show_workspace(str(input.pr_workspace_written() or ""))

    @reactive.effect
    @reactive.event(input.pr_workspace_item)
    async def open_item() -> None:
        base = root.get()
        if base is None:
            return
        relative = str(input.pr_workspace_item() or "")
        try:
            await asyncio.to_thread(mounted_root, str(base))
            path = await asyncio.to_thread(project_path, base, relative)
            if path.is_dir():
                await navigate(base, relative)
            else:
                result = await asyncio.to_thread(preview, base, relative)
                opened.set(list(dict.fromkeys([*opened.get(), relative]))[-8:])
                selected.set(relative)
                content.set(result)
        except failures as error:
            content.set(("text", str(error)))

    @reactive.effect
    @reactive.event(input.pr_workspace_changes)
    async def changes() -> None:
        base = root.get()
        if base is None:
            return
        relative = selected.get() if input.pr_workspace_changes() == "file" else ""
        try:
            await asyncio.to_thread(mounted_root, str(base))
            result = await asyncio.to_thread(git_view, base, relative)
        except failures as error:
            result = str(error)
        content.set(("text", result))

    @reactive.effect
    @reactive.event(input.pr_workspace_selected)
    async def select_opened_file() -> None:
        relative = str(input.pr_workspace_selected() or "")
        base = root.get()
        if base is None or relative == selected.get() or relative not in opened.get():
            return
        try:
            result = await asyncio.to_thread(preview, mounted_root(str(base)), relative)
        except failures as error:
            result = ("text", str(error))
        selected.set(relative)
        content.set(result)

    def download_name() -> str:
        return Path(selected.get()).name or "file"

    @render.download(filename=download_name)
    def pr_workspace_download() -> str:
        base = root.get()
        relative = selected.get()
        if base is None or not relative:
            raise ValueError("请先选择文件")
        path = project_path(mounted_root(str(base)), relative)
        if not path.is_file():
            raise ValueError("请选择普通文件")
        return str(path)

    @render.ui
    def pr_workspace_files() -> Any:
        directory = folder.get()
        mode, text = content.get()
        label = selected.get()
        if mode == "image":
            body = ui.tags.img(src=text, alt=label, class_="workspace-image")
        elif mode == "pdf":
            body = ui.tags.iframe(
                src=text, sandbox="", title=label, class_="workspace-document"
            )
        elif mode == "audio":
            body = ui.tags.audio(src=text, controls=True, preload="none")
        elif mode == "markdown":
            body = ui.div(ui.HTML(_MARKDOWN.render(text)), class_="workspace-markdown")
        else:
            body = ui.tags.pre(text)
        tabs = opened.get()
        if tabs:
            body = ui.navset_underline(
                *[
                    ui.nav_panel(
                        Path(path).name, body if path == label else None, value=path
                    )
                    for path in tabs
                ],
                id="pr_workspace_selected",
                selected=label,
            )
        parent = Path(directory).parent.as_posix()
        return ui.div(
            ui.div(
                event_button(
                    "上一级", "pr_workspace_item", "" if parent == "." else parent
                )
                if directory
                else None,
                ui.tags.code(directory or "/"),
                event_button("项目变更", "pr_workspace_changes", "project"),
                event_button("文件差异", "pr_workspace_changes", "file")
                if selected.get()
                else None,
                ui.download_link("pr_workspace_download", "下载文件")
                if selected.get()
                else None,
                class_="workspace-tools",
            ),
            ui.div(
                ui.div(
                    *[
                        event_button(
                            ("▸ " if is_dir else "") + name,
                            "pr_workspace_item",
                            (Path(directory) / name).as_posix(),
                        )
                        for name, is_dir in files.get()
                    ],
                    ui.div("此目录为空", class_="workspace-empty")
                    if not files.get()
                    else None,
                    class_="workspace-list",
                ),
                ui.div(ui.strong(selected.get()), body, class_="workspace-preview"),
                class_="workspace-grid",
            ),
            class_="pr-workspace-modal",
        )

    @reactive.effect
    @reactive.event(input.pr_branch_open)
    async def open_branches() -> None:
        sid = str(wb.read(wb.active_sid) or "")
        if not sid or sid.startswith("draft:"):
            wb.list_status.set("先打开一个有历史的会话，再查看分支")
            return
        try:
            thread = data.get(native_thread_id(sid))
            nodes = await asyncio.to_thread(data.branch_nodes, thread)
        except failures as error:
            wb.list_status.set(str(error))
            return
        depth: dict[str, int] = {}
        rows = []
        for node in nodes:
            depth[node["id"]] = min(5, depth.get(node["parent"], -1) + 1)
            rows.append(
                ui.div(
                    ui.span(
                        ("末端 · " if node["leaf"] else "") + node["text"],
                        title=node["text"],
                    ),
                    event_button(
                        "从这里继续",
                        "pr_branch_continue",
                        json.dumps([sid, node["id"], True]),
                    ),
                    event_button(
                        "编辑这条消息",
                        "pr_branch_continue",
                        json.dumps([sid, node["id"], False]),
                    )
                    if node["role"] == "user"
                    else None,
                    style=f"margin-inline-start:{depth[node['id']] * 10}px",
                    class_="branch-row",
                )
            )
        ui.modal_show(
            ui.modal(
                ui.div(*rows, class_="branch-list pr-branch-list")
                if rows
                else ui.div("此会话暂无可分叉历史", class_="pr-branch-list"),
                title="会话分支",
                size="l",
                easy_close=True,
            ),
            session=session,
        )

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
            ui.modal_remove(session=session)
            await wb.activate(provider_sid(PROVIDER, branch.id))
            if draft:
                await session.send_custom_message(
                    "pr_insert", {"text": draft, "replace": True}
                )
        except (OSError, ValueError, TypeError, RuntimeError) as error:
            wb.list_status.set(f"分叉失败：{error}")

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
                service = wb.pool.get(wb.read(wb.active_sid))
                commands = await service.commands() if service is not None else []
                items = [
                    {"label": "/" + command["name"], "value": "/" + command["name"]}
                    for command in commands
                    if isinstance(command.get("name"), str)
                    and command["name"].casefold().startswith(prefix)
                ][:12]
        except failures:
            items = []
        await session.send_custom_message(
            "pr_completions",
            {"sequence": payload.get("sequence"), "items": items},
        )
