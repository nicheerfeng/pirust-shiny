"""Pi Rust 工作台入口：装配页面、绑定事件、启动服务。

这个文件只做装配，不放业务：
    页面结构在 workbench/ui.py
    响应式状态与回合在 workbench/state.py
    事件在 workbench/handlers.py 与 workbench/settings.py
"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from shiny import App, Inputs, Outputs, Session

from workbench import config, data, handlers, settings
from workbench.api import register as register_attachment_api
from workbench.agent import PirustService
from workbench.config import ensure_default_project, public_catalog
from workbench.kernel import ASSET_DIR, DEFAULT_CWD, THREAD_LIST_LIMIT, WORKSPACE, prepare
from workbench.state import Defaults, Workbench
from workbench.ui import build_app_ui
from workbench.workspace import register as register_workspace


@dataclass
class WebConfig:
    """启动时的默认值；之后由用户在设置或侧栏里覆盖。"""

    cwd: str
    model: str
    thinking: str
    thread_list_limit: int = THREAD_LIST_LIMIT


def load_config() -> WebConfig:
    values = config.defaults()
    _, default_model, default_thinking = PirustService.ui_options()
    root = Path(config.service_root())
    cwd = values.get("cwd")
    if not cwd or not Path(cwd).is_dir() or not config.is_in_service_root(str(cwd), root):
        visible_projects, _ = config.split_projects_by_service_root()
        if visible_projects and Path(visible_projects[0]["path"]).is_dir():
            cwd = visible_projects[0]["path"]
        elif root.is_dir():
            cwd = str(root)
        elif DEFAULT_CWD.is_dir():
            cwd = str(DEFAULT_CWD)
        else:
            cwd = str(WORKSPACE)
    return WebConfig(
        cwd=str(Path(cwd)),
        model=values.get("model") or default_model,
        thinking=values.get("thinking") or default_thinking,
        thread_list_limit=THREAD_LIST_LIMIT,
    )


prepare()
data.initialize()
ensure_default_project()

CONFIG = load_config()
MODEL_CHOICES, PI_DEFAULT_MODEL, PI_DEFAULT_EFFORT = PirustService.ui_options()
THINKING_OPTIONS: list[str] = [str(level) for level in config.THINKING_LEVELS]
_ACTIVE_WORKBENCHES: set[Workbench] = set()
_BOOT_TASKS: set[asyncio.Task[Any]] = set()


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
    _ACTIVE_WORKBENCHES.add(wb)

    handlers.register(wb)
    settings.register_settings(wb)
    register_workspace(wb)

    def _cleanup() -> None:
        _ACTIVE_WORKBENCHES.discard(wb)
        wb.close()

    session.on_ended(_cleanup)

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if loop is not None:
        boot_task = loop.create_task(wb.boot())
        _BOOT_TASKS.add(boot_task)
        boot_task.add_done_callback(_BOOT_TASKS.discard)


async def _on_shutdown() -> None:
    for task in list(_BOOT_TASKS):
        task.cancel()
    _BOOT_TASKS.clear()
    for wb in list(_ACTIVE_WORKBENCHES):
        with contextlib.suppress(RuntimeError, OSError):
            wb.close()
    _ACTIVE_WORKBENCHES.clear()


app = App(
    build_app_ui(
        catalog=public_catalog(),
        model_choices=MODEL_CHOICES,
        default_model=PI_DEFAULT_MODEL,
        default_effort=PI_DEFAULT_EFFORT,
    ),
    server,
    static_assets=ASSET_DIR,
)
app.on_shutdown(_on_shutdown)
register_attachment_api(app.starlette_app)
