"""通用 AI 悬浮窗组件（同 DOM 搬家，不维护第二套聊天状态或 runtime）。

仅依赖标准 Shiny 与 `.pr-root` 约定，可直接复制本目录的
`float_widget.py` / `float_widget.js` / `float_widget.css` 到任意 Shiny 宿主应用。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from htmltools import HTMLDependency
from shiny import ui

ASSET_DIR = Path(__file__).resolve().parent


# 构建悬浮窗前端静态资源依赖（同源挂载 CSS 与 JS）。
def float_widget_dependency() -> HTMLDependency:
    return HTMLDependency(
        name="pr-float-widget",
        version="1.0.0",
        source={"subdir": str(ASSET_DIR)},
        stylesheet={"href": "float_widget.css"},
        script={"src": "float_widget.js"},
    )


# 生成右下角悬浮入口按钮与居中浮窗容器（将 source_selector 对应的 .pr-root 原节点搬入浮窗）。
def floating_ai_shell(
    *,
    source_selector: str = "#pr_embed_mount > .pr-root",
    title: str = "AI 工作区",
    expand_label: str = "进入工作区",
    button_title: str = "打开 AI 悬浮窗（可拖动）",
    expand_event: str = "pr_float_expand",
    show_expand: bool = True,
) -> Any:
    header_actions: list[Any] = []
    if show_expand:
        header_actions.append(
            ui.tags.button(
                expand_label,
                id="pr_float_expand",
                type="button",
                class_="pr-float-expand",
            )
        )
    header_actions.append(
        ui.tags.button(
            "×",
            id="pr_float_close",
            type="button",
            class_="pr-float-close",
            title="关闭浮窗",
            aria_label="关闭浮窗",
        )
    )

    # 轻量内置气泡图标，避免引入额外图标库依赖。
    bubble_svg = ui.HTML(
        '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" '
        'stroke="currentColor" stroke-width="2" stroke-linecap="round" '
        'stroke-linejoin="round" aria-hidden="true">'
        '<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>'
        "</svg>"
    )

    return ui.TagList(
        float_widget_dependency(),
        ui.tags.button(
            bubble_svg,
            id="pr_float_btn",
            class_="pr-float-btn",
            type="button",
            title=button_title,
            aria_label=button_title,
            **{
                "data-pr-float-source": source_selector,
                "data-pr-float-expand-event": expand_event,
            },
        ),
        ui.div(
            ui.div(
                ui.div(
                    ui.span(title, class_="pr-float-title"),
                    *header_actions,
                    class_="pr-float-header",
                ),
                ui.div(id="pr_float_mount", class_="pr-float-mount"),
                class_="pr-float-dialog",
                role="dialog",
                **{"aria-label": title},
            ),
            id="pr_float_overlay",
            class_="pr-float-overlay",
            hidden=True,
        ),
    )
