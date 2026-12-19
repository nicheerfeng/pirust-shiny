"""最小双 Tab 演示壳：展示如何在任意宿主 Shiny 页面中用悬浮按钮复用同一个 .pr-root。

启动方式（在 pirust-shiny 仓库根目录执行）：
    python -m shiny run --host 127.0.0.1 --port 8001 examples/float_embed/demo_app.py
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from shiny import App, Inputs, Outputs, Session, reactive, ui

import app as core_app
from float_widget import floating_ai_shell
from workbench.config import public_catalog
from workbench.kernel import ASSET_DIR
from workbench.ui import build_app_ui


# 递归查找 build_app_ui() 中的单个 .pr-root 根节点，避免重复维护第二套 UI。
def _find_pr_root(node: Any) -> Any | None:
    attrs = getattr(node, "attrs", None) or {}
    if "pr-root" in str(attrs.get("class") or "").split():
        return node
    children = getattr(node, "children", None)
    if children:
        for child in children:
            found = _find_pr_root(child)
            if found is not None:
                return found
    return None


# 从完整工作台页面中提取单个 .pr-root 根节点，避免重复维护第二套 UI。
def _extract_pr_root() -> Any:
    page = build_app_ui(
        catalog=public_catalog(),
        model_choices=core_app.MODEL_CHOICES,
        default_model=core_app.PI_DEFAULT_MODEL,
        default_effort=core_app.PI_DEFAULT_EFFORT,
    )
    found = _find_pr_root(page)
    if found is not None:
        return found
    raise RuntimeError("未在 build_app_ui() 中找到 .pr-root 容器")


DEMO_CSS = """
html, body { height: 100%; margin: 0; overflow: hidden; background: var(--td-bg); color: var(--td-text); }
.demo-shell { display: grid; grid-template-rows: 42px minmax(0, 1fr); height: 100dvh; width: 100%; overflow: hidden; }
.demo-tabs { display: flex; align-items: center; gap: 6px; padding: 0 12px; border-bottom: 1px solid var(--td-border); background: var(--td-surface); }
.demo-brand { font-size: 13px; font-weight: 700; margin-right: 10px; color: var(--td-text); }
.demo-tab { height: 28px; padding: 0 12px; border: 1px solid transparent; border-radius: var(--td-radius-sm); background: transparent; color: var(--td-muted); font-size: 12.5px; cursor: pointer; }
.demo-tab.is-active { background: var(--td-primary-soft); border-color: var(--td-primary-border); color: var(--td-primary-ink); font-weight: 600; }
.demo-pages { position: relative; min-height: 0; overflow: hidden; }
.demo-page { position: absolute; inset: 0; }
.demo-page[hidden] { display: block !important; visibility: hidden; pointer-events: none; z-index: 0; }
.demo-page:not([hidden]) { visibility: visible; pointer-events: auto; z-index: 1; }
#pr_embed_mount { width: 100%; height: 100%; min-height: 0; }
.demo-blank { height: 100%; display: grid; place-items: center; padding: 24px; text-align: center; }
.demo-blank-card { max-width: 460px; padding: 24px 28px; border: 1px solid var(--td-border); border-radius: var(--td-radius-lg); background: var(--td-surface); box-shadow: var(--td-shadow-sm); }
.demo-blank-card h2 { margin: 0 0 8px; font-size: 16px; color: var(--td-text); }
.demo-blank-card p { margin: 0; font-size: 13px; line-height: 1.7; color: var(--td-muted); }
"""

DEMO_JS = """
document.addEventListener("click", (event) => {
  const btn = event.target.closest("[data-demo-tab]");
  if (!btn) return;
  const tab = btn.dataset.demoTab;
  window.PrFloatWidget?.close?.();
  document.documentElement.dataset.prActiveTab = tab;
  document.querySelectorAll("[data-demo-tab]").forEach((el) => {
    el.classList.toggle("is-active", el.dataset.demoTab === tab);
  });
  document.querySelectorAll("[data-demo-page]").forEach((el) => {
    el.hidden = el.dataset.demoPage !== tab;
  });
  window.dispatchEvent(new Event("resize"));
});
document.addEventListener("pr-float:expand", () => {
  document.querySelector('[data-demo-tab="ai"]')?.click();
});
document.documentElement.dataset.prActiveTab = "blank";
"""


def build_demo_ui() -> Any:
    return ui.page_fillable(
        ui.busy_indicators.use(pulse=False),
        ui.tags.style(DEMO_CSS),
        ui.tags.script(DEMO_JS),
        ui.div(
            ui.tags.header(
                ui.span("Pi Rust · 浮窗嵌入演示", class_="demo-brand"),
                ui.tags.button("空白宿主页", type="button", class_="demo-tab is-active", **{"data-demo-tab": "blank"}),
                ui.tags.button("AI 工作台", type="button", class_="demo-tab", **{"data-demo-tab": "ai"}),
                class_="demo-tabs",
            ),
            ui.div(
                ui.div(
                    ui.div(
                        ui.div(
                            ui.tags.h2("模拟宿主业务页面"),
                            ui.tags.p(
                                "点击右下角悬浮按钮即可打开 AI 工作台；关闭浮窗时会将同一个 .pr-root 原位归还，"
                                "会话、草稿与 Shiny 绑定完全保留。也可拖动按钮调整位置。"
                            ),
                            class_="demo-blank-card",
                        ),
                        class_="demo-blank",
                    ),
                    **{"data-demo-page": "blank"},
                    class_="demo-page",
                ),
                ui.div(
                    ui.div(_extract_pr_root(), id="pr_embed_mount"),
                    **{"data-demo-page": "ai"},
                    class_="demo-page",
                    hidden=True,
                ),
                class_="demo-pages",
            ),
            class_="demo-shell",
        ),
        floating_ai_shell(source_selector="#pr_embed_mount > .pr-root"),
        padding=0,
        title="Pi Rust · 悬浮嵌入演示",
    )


def server(input: Inputs, output: Outputs, session: Session) -> None:
    core_app.server(input, output, session)

    @reactive.effect
    @reactive.event(input.pr_float_expand)
    def _on_expand() -> None:
        # 前端已同步切换 Tab，这里留作宿主按需记录导航状态或埋点的示例入口。
        pass


app = App(build_demo_ui(), server, static_assets=ASSET_DIR)
app.on_shutdown(core_app._on_shutdown)
core_app.register_attachment_api(app.starlette_app)
