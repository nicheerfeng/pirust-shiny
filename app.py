"""Pi Rust 工作台入口：装配页面、绑定事件、启动服务。

这个文件只做装配，不放业务：
    页面结构在 workbench/ui.py
    响应式状态与回合在 workbench/state.py
    事件在 workbench/handlers.py 与 workbench/settings.py
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from shiny import App, Inputs, Outputs, Session

from workbench import config, data, handlers, settings
from workbench.agent import PirustService
from workbench.config import public_catalog
from workbench.kernel import ASSET_DIR, WORKSPACE, prepare
from workbench.state import Defaults, Workbench
from workbench.ui import build_app_ui
from workbench.workspace import register as register_workspace


@dataclass
class WebConfig:
    """启动时的默认值；之后由用户在设置或侧栏里覆盖。"""

    cwd: str
    model: str
    thinking: str
    thread_list_limit: int = 200


def load_config() -> WebConfig:
    values = config.defaults()
    _, default_model, default_thinking = PirustService.ui_options()
    cwd = values.get("cwd")
    if not cwd or not Path(cwd).is_dir():
        cwd = str(WORKSPACE)
    return WebConfig(
        cwd=str(Path(cwd)),
        model=values.get("model") or default_model,
        thinking=values.get("thinking") or default_thinking,
    )


prepare()
data.initialize()

CONFIG = load_config()
MODEL_CHOICES, PI_DEFAULT_MODEL, PI_DEFAULT_EFFORT = PirustService.ui_options()
THINKING_OPTIONS: list[str] = [str(level) for level in config.THINKING_LEVELS]


def server(input: Inputs, output: Outputs, session: Session) -> None:
    wb = Workbench(
        input,
        output,
        session,
        Defaults(
            cwd=CONFIG.cwd,
            model=CONFIG.model,
            thinking=CONFIG.thinking,
            thread_list_limit=CONFIG.thread_list_limit,
        ),
        THINKING_OPTIONS,
    )
    handlers.register(wb)
    settings.register_settings(wb)
    register_workspace(wb)
    session.on_ended(wb.close)
    session.on_flushed(wb.boot)


app = App(
    build_app_ui(
        catalog=public_catalog(enabled_only=True),
        model_choices=MODEL_CHOICES,
        default_model=PI_DEFAULT_MODEL,
        default_effort=PI_DEFAULT_EFFORT,
    ),
    server,
    static_assets=ASSET_DIR,
)
