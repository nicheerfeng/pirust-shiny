"""Pi Rust 工作台：单渠道（pi-rust）Agent 对话界面。

UI 与消息渲染沿用参考项目 codex-pi-webagent 的结构：
服务端生成 HTML，chat_renderer.js 只做 hydrate / token / finalize / switch 增量补丁。
"""

from __future__ import annotations

import asyncio
import inspect
import json
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from shiny import App, Inputs, Outputs, Session, reactive, render, ui

import pirust_attachments as attachments_util
import pirust_directory_picker as pickers
import pirust_history as history
import pirust_models as models
from chat_runtime import ChatRuntime, ThreadMeta
import pirust_config
from pirust_config import (
    ATTACHMENTS,
    binary_problem,
    describe_platform,
    discover_runners,
    prepare,
    runner_choice,
    save_runner_choice,
)
from pirust_service import (
    PirustService,
    PirustSettings,
    ThreadSummary,
    native_thread_id,
    provider_sid,
)

prepare()
history.initialize()

BASE_DIR = Path(__file__).parent
ASSET_DIR = BASE_DIR / "www"


# ──────────────────────────────────────────────────────────────────────────────
# 配置
# ──────────────────────────────────────────────────────────────────────────────

@dataclass
class WebConfig:
    default_cwd: str
    default_model: str
    default_thinking: str
    thread_list_limit: int


def load_config() -> WebConfig:
    values = models.defaults()
    catalog, default_model, default_thinking = PirustService.ui_options()
    cwd = values.get("cwd")
    if not cwd or not Path(cwd).is_dir():
        from pirust_config import WORKSPACE

        cwd = str(WORKSPACE)
    return WebConfig(
        default_cwd=str(Path(cwd)),
        default_model=values.get("model") or default_model,
        default_thinking=values.get("thinking") or default_thinking,
        thread_list_limit=200,
    )


CONFIG = load_config()
MODEL_CHOICES, PI_DEFAULT_MODEL, PI_DEFAULT_EFFORT = PirustService.ui_options()
THINKING_OPTIONS = ["off", "minimal", "low", "medium", "high", "xhigh", "max"]


def read_asset(filename: str) -> str:
    return (ASSET_DIR / filename).read_text(encoding="utf-8")


def choices(values: list[str], empty_label: str | None = None) -> dict[str, str]:
    return {v: (empty_label if v == "" and empty_label is not None else v) for v in values}


def action_button(input_id: str, label: str, class_name: str = "nb-modal-btn") -> Any:
    return ui.tags.button(
        label,
        type="button",
        class_=class_name,
        onclick=f"Shiny.setInputValue('{input_id}', Math.random(), {{priority: 'event'}})",
    )


def wrap_desc(text: str, width: int = 20) -> str:
    raw = str(text or "")
    return "\n".join(raw[i : i + width] for i in range(0, len(raw), width))


# ──────────────────────────────────────────────────────────────────────────────
# 侧栏线程行
# ──────────────────────────────────────────────────────────────────────────────

def thread_row(item: ThreadMeta, active_sid: str, runtime: ChatRuntime) -> Any:
    active = " active" if item.sid == active_sid else ""
    badge_text = (
        "RUN" if runtime.is_generating(item.sid)
        else "LOAD" if runtime.is_loading(item.sid)
        else "Done"
    )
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
            row_action("rename", "bi bi-pencil", "重命名"),
            row_action("fork", "bi bi-git", "从末尾分叉"),
            row_action("archive", "bi bi-archive", "归档"),
            class_="thread-row-actions",
        ),
        ui.tags.span(badge_text, {"data-sid": item.sid}, class_="thread-badge"),
        {"data-sid": item.sid},
        class_=f"thread-row{active}",
    )


def thread_rows(
    items: list[ThreadMeta],
    active_sid: str,
    runtime: ChatRuntime,
    root_limit: int | None = None,
    placeholder: bool = True,
) -> list[Any]:
    rows = [thread_row(item, active_sid, runtime) for item in items[:root_limit] if item.sid]
    if not rows and placeholder:
        rows.append(ui.div("还没有会话", class_="thread-row"))
    return rows


def meta_from_summary(item: ThreadSummary) -> ThreadMeta:
    return ThreadMeta(
        sid=item.thread_id,
        title=item.title or item.preview or item.thread_id,
        cwd=item.cwd,
        source=item.source,
        updated_at=item.updated_at,
        parent_thread_id=item.parent_thread_id,
        source_kind=item.source_kind,
        provider=item.provider,
    )


# ──────────────────────────────────────────────────────────────────────────────
# Token 面板
# ──────────────────────────────────────────────────────────────────────────────

def _total(value: Any) -> int:
    if not isinstance(value, dict):
        return 0
    try:
        return int(value.get("totalTokens") or value.get("total_tokens") or 0)
    except (TypeError, ValueError):
        return 0


# ──────────────────────────────────────────────────────────────────────────────
# 设置页版式：分节标题 → 边框卡片 → 一行一项（左名称右控件）
# ──────────────────────────────────────────────────────────────────────────────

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
        (ui.div(control, class_="settings-row-control") if control is not None else None),
        class_="settings-row-head",
    )
    return ui.div(
        head,
        (ui.div(children, class_="settings-row-body") if children is not None else None),
        class_="settings-row",
    )


# ──────────────────────────────────────────────────────────────────────────────
# 页面
# ──────────────────────────────────────────────────────────────────────────────

def build_head_content() -> Any:
    return ui.head_content(
        ui.tags.link(rel="icon", href="pi-rust-logo.svg", type="image/svg+xml"),
        ui.tags.link(
            rel="stylesheet",
            href="https://cdn.jsdelivr.net/npm/bootstrap-icons@1.11.3/font/bootstrap-icons.min.css",
        ),
        ui.tags.style(read_asset("chat.css")),
        ui.tags.style(read_asset("app.css")),
        ui.tags.style(read_asset("settings.css")),
        ui.tags.script(read_asset("marked.min.js")),
        ui.tags.script(
            json.dumps({
                "items": [
                    {"key": f'{i["provider"]}/{i["id"]}', "name": i["name"],
                     "provider": i["provider"], "id": i["id"]}
                    for i in models.public_catalog()
                ]
            }, ensure_ascii=False),
            type="application/json",
            id="model-catalog-data",
        ),
        ui.tags.script(src="chat_renderer.js"),
        ui.tags.script(
            """
            (function () {
              function ready(fn) {
                if (!window.Shiny || typeof window.Shiny.addCustomMessageHandler !== "function") {
                  setTimeout(function () { ready(fn); }, 60);
                  return;
                }
                fn();
              }
              ready(function () {
                window.Shiny.addCustomMessageHandler("nb_clear_attachments", function (msg) {
                  var host = document.getElementById(msg.input_id || "chat_attachments");
                  if (!host) return;
                  var field = host.querySelector('input[type="file"]') || host;
                  if (field && field.type === "file") field.value = "";
                });
                // ── 模型选择器：搜索 + 列表 ────────────────────────────────
                var modelCatalog = [];
                try {
                  var seed = document.getElementById("model-catalog-data");
                  if (seed && seed.textContent) modelCatalog = (JSON.parse(seed.textContent).items || []);
                } catch (err) { modelCatalog = []; }
                function modelSelect() { return document.getElementById("model"); }
                function modelLabelNode() { return document.querySelector(".model-picker-label"); }
                function syncModelLabel() {
                  var sel = modelSelect(), label = modelLabelNode();
                  if (!sel || !label) return;
                  var hit = modelCatalog.find(function (i) { return i.key === sel.value; });
                  label.textContent = hit ? hit.name : (sel.value || "选择模型");
                }
                function renderModelList(query) {
                  var list = document.getElementById("model-list");
                  if (!list) return;
                  var q = (query || "").trim().toLowerCase();
                  var items = modelCatalog.filter(function (i) {
                    return !q || i.name.toLowerCase().includes(q)
                      || i.provider.toLowerCase().includes(q) || i.id.toLowerCase().includes(q);
                  });
                  var sel = modelSelect();
                  list.replaceChildren();
                  if (!items.length) {
                    var empty = document.createElement("div");
                    empty.className = "model-empty";
                    empty.textContent = "没有匹配的模型";
                    list.append(empty);
                    return;
                  }
                  items.forEach(function (item) {
                    var row = document.createElement("button");
                    row.type = "button";
                    row.className = "model-item" + (sel && sel.value === item.key ? " is-active" : "");
                    row.setAttribute("role", "option");
                    var name = document.createElement("span");
                    name.className = "model-item-name";
                    name.textContent = item.name;
                    var meta = document.createElement("span");
                    meta.className = "model-item-meta";
                    meta.textContent = item.provider + " / " + item.id;
                    row.append(name, meta);
                    row.addEventListener("click", function () {
                      var target = modelSelect();
                      if (target) {
                        target.value = item.key;
                        target.dispatchEvent(new Event("change", { bubbles: true }));
                      }
                      window.Shiny.setInputValue("model", item.key, { priority: "event" });
                      syncModelLabel();
                      closeModelPicker();
                    });
                    list.append(row);
                  });
                }
                function openModelPicker() {
                  var pop = document.getElementById("model-picker-pop");
                  var btn = document.getElementById("model-picker-btn");
                  if (!pop) return;
                  if (!modelCatalog.length && window.Shiny) {
                    window.Shiny.setInputValue("model_catalog_request", Date.now(), { priority: "event" });
                  }
                  pop.hidden = false;
                  if (btn) btn.setAttribute("aria-expanded", "true");
                  var search = pop.querySelector(".model-search");
                  if (search) { search.value = ""; search.focus(); }
                  renderModelList("");
                }
                function closeModelPicker() {
                  var pop = document.getElementById("model-picker-pop");
                  var btn = document.getElementById("model-picker-btn");
                  if (pop) pop.hidden = true;
                  if (btn) btn.setAttribute("aria-expanded", "false");
                }
                document.addEventListener("click", function (e) {
                  if (e.target.closest("#model-picker-btn")) {
                    var pop = document.getElementById("model-picker-pop");
                    if (pop && pop.hidden) openModelPicker(); else closeModelPicker();
                    return;
                  }
                  if (!e.target.closest(".model-picker")) closeModelPicker();
                });
                document.addEventListener("input", function (e) {
                  if (e.target.classList && e.target.classList.contains("model-search")) {
                    renderModelList(e.target.value);
                  }
                });
                document.addEventListener("keydown", function (e) {
                  if (e.key === "Escape") closeModelPicker();
                });
                window.Shiny.addCustomMessageHandler("nb_model_catalog", function (msg) {
                  modelCatalog = msg.items || [];
                  syncModelLabel();
                  var pop = document.getElementById("model-picker-pop");
                  if (pop && !pop.hidden) {
                    var search = pop.querySelector(".model-search");
                    renderModelList(search ? search.value : "");
                  }
                });
                setInterval(syncModelLabel, 400);

                window.Shiny.addCustomMessageHandler("nb_copy_text", function (msg) {
                  if (msg.text && navigator.clipboard) navigator.clipboard.writeText(msg.text);
                });
                window.Shiny.addCustomMessageHandler("nb_compose_extra", function (msg) {
                  var node = document.querySelector(".compose-context");
                  if (node) node.textContent = msg.context || "";
                });

                // bslib 的 submit-textarea 提交在本环境不生效，这里自己接管发送。
                function submitDraft() {                  var ta = document.getElementById("chat_draft");
                  var btn = document.getElementById("chat_compose_action");
                  if (!ta) return;
                  if (btn && btn.dataset.generating === "1") return; // 生成中：交给 stop 逻辑
                  var value = ta.value;
                  if (!value.trim()) return;
                  ta.value = "";
                  ta.dispatchEvent(new Event("input", { bubbles: true }));
                  window.Shiny.setInputValue("chat_draft", value, { priority: "event" });
                }
                window.nbSubmitDraft = submitDraft;

                document.addEventListener("keydown", function (e) {
                  if (e.target && e.target.id === "chat_draft" && e.key === "Enter"
                      && !e.shiftKey && !e.isComposing && e.keyCode !== 229) {
                    e.preventDefault();
                    submitDraft();
                  }
                }, true);

                document.addEventListener("click", function (e) {
                  if (e.target.closest && e.target.closest("#chat_compose_action")) {
                    var btn = document.getElementById("chat_compose_action");
                    if (btn && btn.dataset.generating === "1") return;
                    submitDraft();
                  }
                }, false);

                // 行内重命名：点铅笔后标题变成输入框，Enter 提交，Esc/失焦取消
                function startInlineRename(btn) {
                  var row = btn.closest(".thread-row");
                  if (!row) return;
                  var label = row.querySelector(".thread-title-text");
                  if (!label || row.querySelector(".thread-rename-input")) return;
                  var sid = row.getAttribute("data-sid") || "";
                  var original = label.textContent;
                  var field = document.createElement("input");
                  field.type = "text";
                  field.className = "thread-rename-input";
                  field.value = original;
                  field.maxLength = 100;
                  label.replaceWith(field);
                  field.focus();
                  field.select();
                  var done = false;
                  function finish(commit) {
                    if (done) return;
                    done = true;
                    var value = (field.value || "").trim();
                    var span = document.createElement("span");
                    span.className = "thread-title-text";
                    span.textContent = commit && value ? value : original;
                    field.replaceWith(span);
                    if (commit && value && value !== original) {
                      window.Shiny.setInputValue("thread_rename", { sid: sid, value: value }, { priority: "event" });
                    }
                  }
                  field.addEventListener("keydown", function (event) {
                    if (event.key === "Enter") { event.preventDefault(); finish(true); }
                    else if (event.key === "Escape") { event.preventDefault(); finish(false); }
                    event.stopPropagation();
                  });
                  field.addEventListener("blur", function () { finish(true); });
                  field.addEventListener("click", function (event) { event.stopPropagation(); });
                }
                window.nbStartInlineRename = startInlineRename;

                document.addEventListener("click", function (e) {
                  var renameBtn = e.target.closest && e.target.closest(".thread-row-action-rename");
                  if (renameBtn) {
                    e.preventDefault();
                    e.stopPropagation();
                    startInlineRename(renameBtn);
                  }
                }, true);
              });
            })();
            """
        ),
    )


def build_app_ui(config: WebConfig) -> Any:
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
                    choices=MODEL_CHOICES or {"": "（没有可用模型）"},
                    selected=PI_DEFAULT_MODEL,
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
                choices=choices(THINKING_OPTIONS),
                selected=PI_DEFAULT_EFFORT,
            ),
            class_="agent-config-select thinking-config",
        ),
        ui.tags.span("", class_="compose-context"),
        class_="compose-toolbar",
    )
    return ui.page_fillable(
        build_head_content(),
        ui.div(
            ui.tags.aside(
                ui.input_action_button("new_thread", "+ 新会话", class_="side-action"),
                ui.tags.button(
                    ui.tags.i(class_="bi bi-search"),
                    ui.tags.span("搜索"),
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
                        ui.tags.span("设置"),
                        id="toggle_settings",
                        type="button",
                        class_="side-action side-action-icon side-action-settings",
                        onclick="Shiny.setInputValue('toggle_settings', Math.random(), {priority: 'event'})",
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
                    class_="sidebar-footer",
                ),
                class_="sidebar",
            ),
            ui.tags.main(
                ui.div(
                    ui.card(
                        ui.card_header(
                            ui.output_ui("chat_title"),
                        ),
                        ui.card_body(
                            ui.div(
                                ui.tags.div(id="chat_renderer_host", class_="nb-chat-host"),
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
            class_="app-shell",
        ),
        height="100vh",
        title="Pi Rust",
        fillable_mobile=True,
    )


# ──────────────────────────────────────────────────────────────────────────────
# 服务端
# ──────────────────────────────────────────────────────────────────────────────

def server(input: Inputs, output: Outputs, session: Session) -> None:
    runtime = ChatRuntime()
    project_cwd = reactive.value(CONFIG.default_cwd)
    thread_list_state = reactive.value([])
    archived_state = reactive.value([])
    active_sid = reactive.value("")
    active_title = reactive.value("新会话")
    sidebar_search_open = reactive.value(False)
    project_collapsed = reactive.value(frozenset())
    sidebar_project_threads_expanded = reactive.value(False)
    sidebar_list_status = reactive.value("正在载入会话…")
    threads_loading = reactive.value(True)
    settings_panel_open = reactive.value(False)
    settings_save_status = reactive.value("")
    provider_selected = reactive.value("")
    provider_mode = reactive.value("browse")  # browse | create | edit
    provider_pending = reactive.value("")
    sidebar_revision = reactive.value(0)

    control_values = {
        "model": CONFIG.default_model,
        "effort": CONFIG.default_thinking,
    }

    def read_reactive(value: reactive.Value[Any]) -> Any:
        with reactive.isolate():
            return value.get()

    def read_input_value(input_id: str, default: str = "") -> str:
        with reactive.isolate():
            value = getattr(input, input_id)()
        return str(value or default)

    def refresh_threads_sync() -> None:
        items = PirustService.list_thread_summaries(limit=CONFIG.thread_list_limit)
        archived = PirustService.list_archived()
        metas = [meta_from_summary(i) for i in items]
        archived_metas = [meta_from_summary(i) for i in archived]
        thread_list_state.set(metas)
        archived_state.set(archived_metas)
        # 把列表元数据回填到运行时，切换会话时才能取到标题与工作目录
        for meta in [*metas, *archived_metas]:
            if meta.sid and meta.sid not in runtime.loaded_sessions:
                runtime.set_meta(meta)
        threads_loading.set(False)
        sidebar_list_status.set(f"{len(items)} 个会话" + (f"，{len(archived)} 个已归档" if archived else ""))

    def touch_sidebar() -> None:
        # 这里可能被非响应式上下文（on_flushed / asyncio 任务）调用，
        # 读值必须走 isolate，否则会抛 “No current reactive context” 并中断整个 flush。
        with reactive.isolate():
            current = sidebar_revision.get()
        sidebar_revision.set(current + 1)

    # ── 服务缓存 ──────────────────────────────────────────────────────────────

    def service_settings(sid: str) -> PirustSettings:
        meta = runtime.thread_meta.get(sid)
        cwd = meta.cwd if meta and meta.cwd else read_reactive(project_cwd)
        return PirustSettings(
            cwd=str(Path(cwd)),
            model=read_input_value("model", control_values["model"]),
            thinking=read_input_value("effort", control_values["effort"]),
            thread_id="" if sid.startswith("draft:") else sid,
        )

    def get_or_create_service(sid: str) -> PirustService:
        for cached_sid, service in list(runtime.service_cache.items()):
            if cached_sid != sid and isinstance(service, PirustService) and service.idle_seconds() >= 1800:
                runtime.service_cache.pop(cached_sid, None)
                service.close()
        service = runtime.service_cache.get(sid)
        settings = service_settings(sid)
        if service is None:
            service = PirustService(settings)
            runtime.service_cache[sid] = service
            return service
        service.touch()
        service.settings.cwd = settings.cwd
        service.settings.model = settings.model
        service.settings.thinking = settings.thinking
        if settings.thread_id:
            service.settings.thread_id = settings.thread_id
        return service

    async def call_service(service: Any, method: str, *args: Any) -> Any:
        function = getattr(service, method)
        if inspect.iscoroutinefunction(function):
            return await function(*args)
        return await asyncio.to_thread(function, *args)

    # ── 推送 ──────────────────────────────────────────────────────────────────

    async def push_renderer(op: str, *, sid: str = "", html_block: str = "", token: str = "",
                             turn_id: str = "", placeholder_text: str = "") -> None:
        await session.send_custom_message(
            "nb_chat_renderer",
            {
                "op": op,
                "sid": sid,
                "html": html_block,
                "token": token,
                "turn_id": turn_id,
                "host_id": "chat_renderer_host",
                "placeholder_id": "chat_renderer_placeholder",
                "placeholder_text": placeholder_text,
            },
        )

    async def push_model_catalog() -> None:
        """把可用模型目录发给前端选择器（名称 + 服务商/模型标识）。"""
        items = [
            {
                "key": f'{i["provider"]}/{i["id"]}',
                "name": i["name"],
                "provider": i["provider"],
                "id": i["id"],
            }
            for i in models.public_catalog()
        ]
        await session.send_custom_message("nb_model_catalog", {"items": items})

    async def push_compose_state() -> None:
        sid = read_reactive(active_sid)
        await session.send_custom_message(
            "nb_chat_compose",
            {
                "button_id": "chat_compose_action",
                "generating": bool(sid and runtime.is_generating(sid)),
                "waiting": False,
                "connected": True,
                "writable": True,
                "has_thread": bool(sid),
                "draft": bool(sid and sid.startswith("draft:")),
            },
        )
        await push_context_usage(sid)

    async def push_context_usage(sid: str) -> None:
        label = ""
        if sid and not sid.startswith("draft:"):
            try:
                snapshot = await asyncio.to_thread(_snapshot_for, sid)
            except Exception:
                snapshot = None
            if snapshot:
                used = int(snapshot.get("used") or 0) or _total(snapshot.get("last"))
                context = int(snapshot.get("context") or 0)
                if context > 0 and used > 0:
                    ratio = used / context * 100
                    label = "<1%" if ratio < 1 else f"{min(100, round(ratio))}%"
        await session.send_custom_message("nb_compose_extra", {"context": label})

    # ── 线程切换 ──────────────────────────────────────────────────────────────

    async def activate_thread(sid: str) -> None:
        if not sid:
            return
        meta = runtime.thread_meta.get(sid)
        if meta is not None:
            active_title.set(meta.title)
        elif not sid.startswith("draft:"):
            try:
                active_title.set(history.get(native_thread_id(sid)).title)
            except Exception:
                pass
        active_sid.set(sid)
        if not sid.startswith("draft:"):
            try:
                row = history.get(native_thread_id(sid))
                if row.cwd:
                    project_cwd.set(row.cwd)
                if row.model:
                    ui.update_select("model", selected=row.model, session=session)
                if row.thinking:
                    ui.update_select("effort", selected=row.thinking, session=session)
            except Exception:
                pass
        await push_compose_state()
        touch_sidebar()
        if sid in runtime.loaded_sessions:
            # 渲染器需要先见到分区再切换，否则 switch 会被忽略
            await push_renderer("hydrate", sid=sid, html_block=runtime.session_html(sid))
            await push_renderer("switch", sid=sid)
            return
        runtime.mark_loading(sid)
        await push_renderer("switch", placeholder_text="正在载入会话…")
        try:
            if sid.startswith("draft:"):
                html_block = runtime.load_history(sid, [])
            else:
                service = get_or_create_service(sid)
                await call_service(service, "resume_thread", sid)
                messages = await call_service(service, "read_thread_messages")
                html_block = runtime.load_history(sid, messages)
        except Exception as exc:
            runtime.unmark_loading(sid)
            sidebar_list_status.set(f"会话恢复失败：{exc}")
            html_block = runtime.load_history(
                sid, [{"role": "assistant", "content": f"会话恢复失败：{exc}"}]
            )
        await push_renderer("hydrate", sid=sid, html_block=html_block)
        if read_reactive(active_sid) == sid:
            await push_renderer("switch", sid=sid)
        touch_sidebar()
        await push_compose_state()

    async def create_thread(target_cwd: str | None = None) -> str:
        sid = f"draft:{uuid.uuid4().hex[:10]}"
        title = "新会话"
        cwd = target_cwd or read_reactive(project_cwd) or (models.project_paths() or [str(CONFIG.default_cwd)])[0]
        if target_cwd:
            project_cwd.set(target_cwd)
        meta = ThreadMeta(sid, title, cwd=cwd, source="draft", provider="pi-rust")
        runtime.set_meta(meta)
        runtime.message_cache[sid] = []
        runtime.loaded_sessions.add(sid)
        thread_list_state.set([meta, *read_reactive(thread_list_state)])
        active_sid.set(sid)
        active_title.set(title)
        try:
            ui.update_select("model", selected=models.resolve_model(""), session=session)
            recent_thinking = models.recent()["thinking"]
            if recent_thinking and recent_thinking in THINKING_OPTIONS:
                ui.update_select("effort", selected=recent_thinking, session=session)
        except Exception:
            pass
        await push_renderer("hydrate", sid=sid, html_block="")
        await push_renderer("switch", sid=sid)
        await push_compose_state()
        touch_sidebar()
        return sid

    async def promote_draft_thread(sid: str) -> str:
        if not sid.startswith("draft:"):
            return sid
        service = get_or_create_service(sid)
        await call_service(service, "start")
        real = service.settings.thread_id
        if not real or real == sid:
            return sid
        native = native_thread_id(real)
        meta = runtime.thread_meta.get(sid)
        runtime.migrate_session(sid, real)
        title = meta.title if meta else "新会话"
        runtime.set_meta(ThreadMeta(real, title, cwd=read_reactive(project_cwd), provider="pi-rust"))
        active_sid.set(real)
        active_title.set(title)
        runtime.unmark_loading(sid)
        # 先移除空的草稿分区；切换由紧随其后的 activate_thread 完成
        await push_renderer("remove", sid=sid)
        refresh_threads_sync()
        touch_sidebar()
        return real

    # ── 回合 ──────────────────────────────────────────────────────────────────

    async def start_turn(sid: str, text: str, attachments: list[dict]) -> None:
        sid = await promote_draft_thread(sid)
        # promote 后 sid 可能已加入 loaded_sessions，必须无条件同步渲染器当前分区
        await activate_thread(sid)
        turn_id = uuid.uuid4().hex[:8]
        display_text = text
        if attachments:
            names = "、".join(a["name"] for a in attachments)
            display_text = f"{text}\n\n[附件：{names}]" if text else f"[附件：{names}]"
        user_html = runtime.append_user_message(sid, display_text, turn_id)
        await push_renderer("append", sid=sid, html_block=user_html)
        if runtime.thread_title(sid) in {"新会话", "New thread"}:
            title = " ".join(text.split())[:48] or "附件会话"
            meta = runtime.thread_meta.get(sid) or ThreadMeta(sid, title, cwd=read_reactive(project_cwd), provider="pi-rust")
            runtime.set_meta(ThreadMeta(sid, title, cwd=meta.cwd, source="pi-rust", provider="pi-rust"))
            active_title.set(title)
            service = runtime.service_cache.get(sid)
            if service is not None:
                try:
                    await call_service(service, "rename_thread", sid, title)
                except Exception:
                    pass
        runtime.mark_generating(sid)
        await push_compose_state()
        touch_sidebar()
        task = asyncio.create_task(run_turn(sid, text, turn_id, attachments))
        runtime.task_cache[sid] = task

    async def run_turn(sid: str, text: str, turn_id: str, attachments: list[dict]) -> None:
        service = get_or_create_service(sid)
        finalized = False

        async def finish(done_sid: str) -> None:
            runtime.settle_process(done_sid, turn_id)
            runtime.unmark_generating(done_sid)
            await push_compose_state()
            touch_sidebar()

        try:
            runtime.append_process_event(sid, turn_id, "progress", "pi-rust 回合开始", "pi-rust")
            await push_renderer("hydrate", sid=sid, html_block=runtime.session_html(sid))
            image_paths = [a["path"] for a in attachments if a.get("kind") == "image"]
            file_paths = [a["path"] for a in attachments if a.get("kind") != "image"]
            prompt = text
            if file_paths:
                prompt += "\n\n本轮上传的文件（按需读取）：\n" + "\n".join(f"- {p}" for p in file_paths)
            answer_parts: list[str] = []
            async for kind, item in service.stream_turn_items(prompt, image_paths):
                current_sid = service.settings.thread_id or sid
                if sid.startswith("draft:") and current_sid != sid:
                    current_sid = sid
                if kind == "event":
                    event = item if isinstance(item, dict) else {"line": str(item)}
                    line = str(event.get("line") or "").strip()
                    event_kind = str(event.get("kind") or "progress")
                    if event_kind == "completed":
                        await finish(current_sid)
                        continue
                    if line:
                        runtime.append_process_event(current_sid, turn_id, event_kind, line, "pi-rust")
                        await push_renderer("hydrate", sid=current_sid, html_block=runtime.session_html(current_sid))
                    continue
                if kind == "delta":
                    token = str(item or "")
                    if token:
                        answer_parts.append(token)
                        runtime.append_assistant_token(current_sid, token, turn_id)
                        await push_renderer("token", sid=current_sid, token=token, turn_id=turn_id)
                    continue
                if kind == "final":
                    content = str(item or "")
                    if content:
                        final_html = runtime.finalize_assistant(current_sid, content, turn_id)
                        await push_renderer("finalize", sid=current_sid, html_block=final_html)
                        finalized = True
                        await finish(current_sid)
                    continue

            answer = "".join(answer_parts).strip()
            if answer and not finalized:
                final_html = runtime.finalize_assistant(sid, answer, turn_id)
                await push_renderer("finalize", sid=sid, html_block=final_html)
            await finish(sid)
            await push_renderer("hydrate", sid=sid, html_block=runtime.session_html(sid))
            if not sid.startswith("draft:"):
                refresh_threads_sync()
                touch_sidebar()
            sidebar_list_status.set(f"已完成：{runtime.thread_title(sid)}")
        except asyncio.CancelledError:
            runtime.settle_process(sid, turn_id)
            final_html = runtime.finalize_assistant(sid, "已停止。", turn_id)
            await push_renderer("finalize", sid=sid, html_block=final_html)
            sidebar_list_status.set(f"已停止：{runtime.thread_title(sid)}")
        except Exception as exc:
            final_html = runtime.finalize_assistant(sid, f"回合失败：{exc}", turn_id)
            await push_renderer("finalize", sid=sid, html_block=final_html)
            sidebar_list_status.set(f"回合失败：{exc}")
        finally:
            await finish(sid)

    # ── 事件 ──────────────────────────────────────────────────────────────────

    @reactive.effect
    @reactive.event(input.new_thread)
    async def new_thread() -> None:
        payload = input.new_thread()
        target = payload.get("cwd") if isinstance(payload, dict) else None
        await create_thread(str(target) if target else None)

    @reactive.effect
    @reactive.event(input.toggle_search)
    def toggle_search() -> None:
        sidebar_search_open.set(not sidebar_search_open.get())

    @reactive.effect
    @reactive.event(input.toggle_project)
    def toggle_project() -> None:
        raw = str(input.toggle_project() or "")
        if not raw or raw == "None":
            return
        current = set(project_collapsed.get())
        current.symmetric_difference_update({raw})
        project_collapsed.set(frozenset(current))

    @reactive.effect
    @reactive.event(input.toggle_project_threads_more)
    def toggle_project_threads_more() -> None:
        sidebar_project_threads_expanded.set(not sidebar_project_threads_expanded.get())

    # 行内按钮：重命名 / 分叉 / 归档
    @reactive.effect
    @reactive.event(input.thread_action)
    async def thread_action() -> None:
        payload = input.thread_action() or {}
        sid = str(payload.get("sid") or "")
        action = str(payload.get("action") or "")
        if not sid or sid.startswith("draft:"):
            return
        if action == "archive":
            try:
                service = runtime.service_cache.get(sid)
                if service is not None:
                    await call_service(service, "archive_thread", sid)
                else:
                    history.update(native_thread_id(sid), archived=1)
                runtime.drop_session(sid)
                if read_reactive(active_sid) == sid:
                    active_sid.set("")
                    active_title.set("新会话")
                    await push_renderer("switch", placeholder_text="请选择会话")
                refresh_threads_sync()
                sidebar_list_status.set("已归档")
            except Exception as exc:
                sidebar_list_status.set(f"归档失败：{exc}")
            touch_sidebar()
        elif action == "fork":
            await _fork(sid)

    @reactive.effect
    @reactive.event(input.thread_rename)
    async def thread_rename() -> None:
        payload = input.thread_rename() or {}
        sid = str(payload.get("sid") or "")
        value = " ".join(str(payload.get("value") or "").split())[:100]
        if not sid or not value or sid.startswith("draft:"):
            return
        try:
            service = runtime.service_cache.get(sid)
            if service is not None:
                await call_service(service, "rename_thread", sid, value)
            else:
                history.update(native_thread_id(sid), title=value)
            meta = runtime.thread_meta.get(sid)
            if meta is not None:
                runtime.set_meta(
                    ThreadMeta(sid, value, cwd=meta.cwd, source=meta.source,
                               updated_at=meta.updated_at, provider=meta.provider)
                )
            if read_reactive(active_sid) == sid:
                active_title.set(value)
            refresh_threads_sync()
            sidebar_list_status.set(f"已重命名：{value}")
        except Exception as exc:
            sidebar_list_status.set(f"重命名失败：{exc}")
        touch_sidebar()

    async def _fork(sid: str) -> None:
        if sid.startswith("draft:"):
            sidebar_list_status.set("请先打开一个有历史的会话")
            return
        if runtime.is_generating(sid):
            sidebar_list_status.set("请在当前回合结束后分叉")
            return
        try:
            source = history.get(native_thread_id(sid))
            branch, _ = await asyncio.to_thread(history.fork, source, None)
        except Exception as exc:
            sidebar_list_status.set(f"分叉失败：{exc}")
            return
        refresh_threads_sync()
        await activate_thread(provider_sid("pi-rust", branch.id))
        sidebar_list_status.set("已从末尾创建分叉")

    @reactive.effect
    @reactive.event(input.toggle_settings)
    def toggle_settings() -> None:
        settings_panel_open.set(not settings_panel_open.get())
        settings_save_status.set("")

    def _snapshot_for(sid: str) -> dict[str, Any] | None:
        """只在给定 sid 上取用量，不读 reactive，可在后台线程里调用。"""
        if not sid or sid.startswith("draft:"):
            return None
        service = runtime.service_cache.get(sid)
        snapshot = service.token_usage_snapshot() if service is not None else None
        if snapshot is None:
            snapshot = PirustService.read_thread_token_usage(sid)
        return snapshot

    @reactive.effect
    @reactive.event(input.refresh_threads)
    async def refresh_thread_list() -> None:
        refresh_threads_sync()
        touch_sidebar()

    @reactive.effect
    @reactive.event(input.save_defaults)
    async def save_settings() -> None:
        try:
            cwd = str(input.settings_cwd() or "").strip()
            if not cwd or not Path(cwd).is_dir():
                raise ValueError("请填写存在的工作目录")
            models.save_cwd(cwd)
            save_runner_choice(str(input.settings_runner() or ""))
            project_cwd.set(str(Path(cwd)))
            hint = binary_problem()
            settings_save_status.set(hint or "已保存")
            refresh_threads_sync()
            touch_sidebar()
        except Exception as exc:
            settings_save_status.set(f"保存失败：{exc}")
    @reactive.effect
    @reactive.event(input.model)
    async def change_model() -> None:
        value = str(input.model() or "")
        sid = read_reactive(active_sid)
        if not value or not sid:
            return
        service = runtime.service_cache.get(sid)
        try:
            if service is None:
                models.remember(value, str(input.effort() or ""))
                return
            await call_service(service, "set_model", value)
            sidebar_list_status.set(f"已切换模型：{value}")
        except Exception as exc:
            sidebar_list_status.set(f"切换模型失败：{exc}")

    @reactive.effect
    @reactive.event(input.effort)
    async def change_effort() -> None:
        value = str(input.effort() or "")
        sid = read_reactive(active_sid)
        if not value or not sid:
            return
        service = runtime.service_cache.get(sid)
        try:
            if service is None:
                models.remember(str(input.model() or ""), value)
                return
            await call_service(service, "set_thinking", value)
            sidebar_list_status.set(f"已切换思考等级：{value}")
        except Exception as exc:
            sidebar_list_status.set(f"切换思考等级失败：{exc}")

    @reactive.effect
    @reactive.event(input.provider_new)
    def provider_new() -> None:
        provider_selected.set("")
        provider_mode.set("create")

    @reactive.effect
    @reactive.event(input.provider_edit_open)
    def provider_edit_open() -> None:
        if provider_selected.get():
            provider_mode.set("edit")

    @reactive.effect
    @reactive.event(input.provider_cancel)
    def provider_cancel() -> None:
        provider_mode.set("browse")

    @reactive.effect
    @reactive.event(input.provider_action)
    async def provider_action() -> None:
        payload = input.provider_action() or {}
        name = str(payload.get("name") or "")
        action = str(payload.get("action") or "")
        if not name:
            return
        if action == "edit":
            provider_selected.set(name)
            provider_mode.set("edit")
        elif action == "copy":
            url = str((models.providers().get(name) or {}).get("baseUrl") or "")
            await session.send_custom_message("nb_copy_text", {"text": url})
        elif action == "delete":
            provider_pending.set(name)
            ui.modal_show(
                ui.modal(
                    ui.p(f"删除服务商「{name}」？"),
                    ui.p("只移除配置，不影响已有会话与存档。", class_="settings-block-desc"),
                    title="删除服务商", easy_close=True,
                    footer=ui.div(
                        ui.modal_button("取消"),
                        ui.input_action_button("provider_delete_yes", "删除", class_="btn-danger"),
                    ),
                ),
                session=session,
            )

    @reactive.effect
    @reactive.event(input.provider_delete_yes)
    async def provider_delete_yes() -> None:
        name = provider_pending.get()
        if not name:
            return
        try:
            models.delete_provider(name)
            provider_pending.set("")
            provider_selected.set("")
            provider_mode.set("browse")
            ui.modal_remove()
            await push_model_catalog()
            settings_save_status.set(f"已删除服务商：{name}")
        except Exception as exc:
            settings_save_status.set(f"删除失败：{exc}")

    @reactive.effect
    @reactive.event(input.save_provider)
    async def save_provider() -> None:
        try:
            name = str(input.provider_id() or "").strip()
            definitions = json.loads(str(input.provider_models() or "[]"))
            models.save_provider(
                name,
                {
                    "api": str(input.provider_api() or "openai-completions"),
                    "baseUrl": str(input.provider_url() or ""),
                    "models": definitions,
                },
                str(input.provider_key() or ""),
            )
            provider_selected.set(name)
            provider_mode.set("browse")
            await push_model_catalog()
            settings_save_status.set("模型资源已保存，新会话生效")
        except Exception as exc:
            settings_save_status.set(f"保存失败：{exc}")

    @reactive.effect
    @reactive.event(input.cancel_settings)
    def cancel_settings() -> None:
        settings_panel_open.set(False)
        settings_save_status.set("")

    @reactive.effect
    @reactive.event(input.project_add_yes)
    def project_add_yes() -> None:
        try:
            entry = models.add_project(str(input.project_add_path() or ""), str(input.project_add_name() or ""))
            project_cwd.set(entry["path"])
            refresh_threads_sync()
            touch_sidebar()
            ui.modal_remove()
            settings_save_status.set(f"已添加项目：{entry['name']}")
        except (ValueError, OSError) as exc:
            settings_save_status.set(f"添加失败：{exc}")

    @reactive.effect
    @reactive.event(input.project_add_open)
    async def project_add_open() -> None:
        """直接弹系统目录选择器；不支持的平台才退化为手动输入。"""
        if not pickers.available():
            project_add_manual_modal()
            return
        try:
            loop = asyncio.get_running_loop()
            picked = await loop.run_in_executor(None, pickers.pick_directory)
        except Exception:
            picked = None
        if not picked:
            return  # 用户取消
        try:
            entry = models.add_project(picked, Path(picked).name)
        except (ValueError, OSError) as exc:
            settings_save_status.set(f"添加失败：{exc}")
            return
        project_cwd.set(entry["path"])
        refresh_threads_sync()
        touch_sidebar()
        settings_save_status.set(f"已添加项目：{entry['name']}")

    def project_add_manual_modal() -> None:
        ui.modal_show(
            ui.modal(
                ui.input_text("project_add_path", "项目路径", placeholder="例如 D:/work/my-project"),
                ui.input_text("project_add_name", "显示名称（可留空）"),
                ui.p("当前系统没有可用的目录对话框，请手动填写路径。", class_="settings-block-desc"),
                title="添加项目", easy_close=True,
                footer=ui.div(
                    ui.modal_button("取消"),
                    ui.input_action_button("project_add_yes", "添加", class_="btn-primary"),
                ),
            ),
            session=session,
        )

    @reactive.effect
    @reactive.event(input.project_remove)
    def project_remove() -> None:
        path = str(input.project_remove() or "")
        if not path or path == "None":
            return
        busy = [
            meta for meta in runtime.thread_meta.values()
            if meta.cwd and Path(meta.cwd).resolve() == Path(path).resolve()
            and meta.sid in runtime.generating_sessions
        ]
        if busy:
            settings_save_status.set("该项目有正在运行的会话，请先停止")
            return
        try:
            models.remove_project(path)
        except (ValueError, OSError) as exc:
            settings_save_status.set(f"移除失败：{exc}")
            return
        if read_reactive(project_cwd) and Path(read_reactive(project_cwd)).resolve() == Path(path).resolve():
            remaining = models.project_paths()
            project_cwd.set(remaining[0] if remaining else "")
        touch_sidebar()

    @reactive.effect
    @reactive.event(input.model_catalog_request)
    async def model_catalog_request() -> None:
        try:
            await push_model_catalog()
        except Exception:
            pass

    @reactive.effect
    @reactive.event(input.thread_select)
    async def select_thread() -> None:
        sid = str(input.thread_select() or "")
        if sid:
            await activate_thread(sid)

    @reactive.effect
    @reactive.event(input.chat_draft)
    async def submit_chat_draft() -> None:
        text = str(input.chat_draft() or "").strip()
        uploads = input.chat_attachments() or []
        if not text and not uploads:
            return
        sid = read_reactive(active_sid)
        if not sid:
            sid = await create_thread()
        if runtime.is_generating(sid):
            sidebar_list_status.set("当前任务仍在返回中")
            return
        attachments = await asyncio.to_thread(
            _persist_uploads,
            sid if sid.startswith("draft:") else native_thread_id(sid),
            uploads,
        )
        await start_turn(sid, text, attachments)
        await session.send_custom_message("nb_clear_attachments", {"input_id": "chat_attachments"})

    @reactive.effect
    @reactive.event(input.chat_stop)
    async def stop_chat_turn() -> None:
        sid = read_reactive(active_sid)
        if not sid:
            return
        service = runtime.service_cache.get(sid)
        if service is not None:
            try:
                await call_service(service, "interrupt")
            except Exception:
                pass
        task = runtime.task_cache.get(sid)
        if task is not None and not task.done():
            task.cancel()

    # ── 输出 ──────────────────────────────────────────────────────────────────

    @output
    @render.ui
    def chat_title() -> Any:
        return ui.div(active_title.get() or "选择会话", class_="chat-card-title")

    @output
    @render.ui
    def search_panel() -> Any:
        active = " active" if sidebar_search_open.get() else ""
        return ui.div(
            ui.input_text("thread_search", None, placeholder="搜索会话"),
            class_=f"search-panel{active}",
        )

    @output
    @render.ui
    def sidebar_threads() -> Any:
        sidebar_revision.get()
        head = ui.div(
            ui.span("项目", class_="side-section-title"),
            ui.div(
                ui.tags.button(
                    ui.tags.i(class_="bi bi-arrow-clockwise"),
                    type="button", class_="side-head-action", title="刷新会话",
                    onclick="Shiny.setInputValue('refresh_threads', Math.random(), {priority: 'event'})",
                ),
                ui.tags.button(
                    ui.tags.i(class_="bi bi-plus-lg"),
                    type="button", class_="side-head-action", title="添加项目",
                    onclick="Shiny.setInputValue('project_add_open', Math.random(), {priority: 'event'})",
                ),
                class_="side-head-actions",
            ),
            class_="side-head",
        )
        if threads_loading.get() and not thread_list_state.get():
            return ui.div(
                head,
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

        keyword = str(input.thread_search() or "").strip().lower() if sidebar_search_open.get() else ""

        def match(item: ThreadMeta) -> bool:
            return not keyword or keyword in item.title.lower() or keyword in item.sid.lower()

        project_list = models.projects()
        mounted = {str(Path(entry["path"]).resolve()).casefold(): entry for entry in project_list}
        # 只显示挂在项目下的会话：移除项目即从界面消失
        visible = [
            item for item in thread_list_state.get()
            if match(item) and item.cwd and str(Path(item.cwd).resolve()).casefold() in mounted
        ]
        buckets: dict[str, list[ThreadMeta]] = {}
        for item in visible:
            buckets.setdefault(str(Path(item.cwd).resolve()).casefold(), []).append(item)

        collapsed = project_collapsed.get()
        root_limit = None if sidebar_project_threads_expanded.get() else 8
        sections = []
        for key, entry in mounted.items():
            items = buckets.get(key, [])
            is_open = entry["path"] not in collapsed
            rows: list[Any] = []
            if is_open:
                rows = thread_rows(items, active_sid.get(), runtime, root_limit, placeholder=False)
                if len(items) > 8:
                    rows.append(
                        ui.tags.button(
                            "收起" if sidebar_project_threads_expanded.get() else f"显示更多（{len(items) - 8}）",
                            class_="thread-more",
                            onclick="Shiny.setInputValue('toggle_project_threads_more', Math.random(), {priority: 'event'})",
                        )
                    )
            sections.append(
                ui.div(
                    ui.div(
                        ui.tags.button(
                            ui.tags.i(class_="bi bi-chevron-down" if is_open else "bi bi-chevron-right"),
                            type="button", class_="project-caret",
                            onclick=f"Shiny.setInputValue('toggle_project', {json.dumps(entry['path'])}, {{priority: 'event'}})",
                        ),
                        ui.tags.button(
                            ui.span("📂", class_="folder-icon"),
                            ui.span(entry["name"], class_="folder-name"),
                            ui.span(str(len(items)), class_="folder-count"),
                            type="button", class_="project-name-btn",
                            title=entry["path"],
                            onclick=f"Shiny.setInputValue('toggle_project', {json.dumps(entry['path'])}, {{priority: 'event'}})",
                        ),
                        ui.div(
                            ui.tags.button(
                                ui.tags.i(class_="bi bi-plus-lg"),
                                type="button", class_="project-action", title="在此项目新建会话",
                                onclick=(
                                    "Shiny.setInputValue('new_thread', "
                                    f"{{cwd: {json.dumps(entry['path'])}}}, {{priority: 'event'}})"
                                ),
                            ),
                            ui.tags.button(
                                ui.tags.i(class_="bi bi-x-lg"),
                                type="button", class_="project-action is-danger", title="从列表移除（不删除磁盘文件）",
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
                )
            )

        if not project_list:
            sections.append(
                ui.div(
                    ui.div("还没有项目", class_="side-empty-title"),
                    ui.div("添加一个目录作为项目，会话按项目归类", class_="side-empty-desc"),
                    ui.tags.button(
                        ui.tags.i(class_="bi bi-folder-plus"),
                        ui.span("添加项目"),
                        type="button", class_="side-empty-btn",
                        onclick="Shiny.setInputValue('project_add_open', Math.random(), {priority: 'event'})",
                    ),
                    class_="side-empty",
                )
            )

        archived = [
            item for item in archived_state.get()
            if match(item) and item.cwd and str(Path(item.cwd).resolve()).casefold() in mounted
        ]
        if archived:
            sections.append(
                ui.div(
                    ui.div("已归档", class_="side-section-title"),
                    ui.div(*thread_rows(archived, active_sid.get(), runtime), class_="thread-list"),
                    class_="side-section",
                )
            )

        return ui.div(
            head,
            ui.div(*sections, class_="side-sections"),
            class_="sidebar-scroll",
        )

    @output
    @render.ui
    def sidebar_status() -> Any:
        return ui.div(sidebar_list_status.get(), class_="sidebar-status")

    @output
    @render.ui
    def attachment_preview() -> Any:
        uploads = input.chat_attachments() or []
        if not uploads:
            return None
        return ui.div(
            *[ui.span(item.get("name", "文件"), class_="attachment-chip") for item in uploads],
            class_="attachment-preview-row",
        )

    @output
    @render.ui
    def settings_panel() -> Any:
        sidebar_revision.get()  # 项目/服务商变更后需要重绘
        active = " active" if settings_panel_open.get() else ""
        options = {f'{i["provider"]}/{i["id"]}': f'{i["name"]} · {i["provider"]}' for i in models.public_catalog()}
        values = models.defaults()
        providers = models.providers()
        runner_hint = binary_problem() or ""
        runners = discover_runners()

        runner_options = {"": "自动（按当前系统）"}
        for item in runners:
            suffix = "" if item["matches_host"] else " · 非本机平台"
            runner_options[item["id"]] = f'{item["label"]}{suffix}'

        selected_provider = provider_selected.get()
        current = providers.get(selected_provider, {})
        model_count = len(current.get("models") or [])
        key_state = "密钥已配置" if str(current.get("apiKey") or "").strip() else "未配置密钥"
        summary = (
            f'{current.get("baseUrl", "")} · {current.get("api", "")} · {model_count} 个模型 · {key_state}'
            if selected_provider and current
            else "新建一个服务商，或选择已有服务商进行修改"
        )

        runner_state = (
            ui.span("不可用", class_="settings-pill is-bad") if runner_hint
            else ui.span("就绪", class_="settings-pill is-ok")
        )

        mode = provider_mode.get()
        draft = providers.get(selected_provider, {}) if mode == "edit" else {}
        draft_models = draft.get("models") or [{"id": "模型标识"}]

        if mode == "browse":
            cards = []
            for name, config in providers.items():
                models_of = config.get("models") or []
                chips = [str(m.get("id") or "") for m in models_of][:6]
                extra = len(models_of) - len(chips)
                has_key = bool(str(config.get("apiKey") or "").strip())
                cards.append(
                    ui.div(
                        ui.div(
                            ui.div(
                                ui.span(class_="provider-dot" + ("" if has_key else " is-muted")),
                                ui.span(name, class_="provider-name"),
                                class_="provider-title",
                            ),
                            ui.div(
                                ui.tags.button(
                                    ui.tags.i(class_="bi bi-pencil"),
                                    type="button", class_="provider-action", title="编辑",
                                    onclick=(
                                        "Shiny.setInputValue('provider_action', "
                                        f"{{name: '{name}', action: 'edit'}}, {{priority: 'event'}})"
                                    ),
                                ),
                                ui.tags.button(
                                    ui.tags.i(class_="bi bi-clipboard"),
                                    type="button", class_="provider-action", title="复制地址",
                                    onclick=(
                                        "Shiny.setInputValue('provider_action', "
                                        f"{{name: '{name}', action: 'copy'}}, {{priority: 'event'}})"
                                    ),
                                ),
                                ui.tags.button(
                                    ui.tags.i(class_="bi bi-trash3"),
                                    type="button", class_="provider-action is-danger", title="删除",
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
                            ui.span(str(config.get("baseUrl") or ""), class_="provider-url"),
                            ui.span(" · ", class_="provider-sep"),
                            ui.span(str(config.get("api") or ""), class_="provider-api"),
                            ui.span(f" · {len(models_of)} 个模型", class_="provider-count"),
                            class_="provider-meta",
                        ),
                        ui.div(
                            *[ui.span(chip, class_="provider-chip") for chip in chips if chip],
                            (ui.span(f"+{extra}", class_="provider-chip is-more") if extra > 0 else None),
                            class_="provider-chips",
                        ) if chips else None,
                        class_="provider-card",
                    )
                )

            provider_card = ui.div(
                ui.div(
                    ui.div(f"模型服务商（{len(providers)}）", class_="settings-block-title"),
                    ui.tags.button(
                        ui.tags.i(class_="bi bi-plus-lg"),
                        ui.tags.span("添加服务商"),
                        type="button", class_="settings-add-btn",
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
        else:
            provider_card = ui.div(
                settings_row(
                    "标识", None,
                    description="仅字母、数字、点、下划线、短横线",
                    children=ui.input_text(
                        "provider_id", None,
                        value=selected_provider if mode == "edit" else "",
                        placeholder="例如 my-gateway",
                    ),
                ),
                ui.div(
                    ui.div(
                        settings_row(
                            "协议",
                            ui.input_select(
                                "provider_api", None,
                                choices=["openai-completions", "openai-responses", "anthropic-messages"],
                                selected=str(draft.get("api") or "openai-completions"),
                            ),
                        ),
                        class_="settings-col",
                    ),
                    ui.div(
                        settings_row(
                            "密钥", None,
                            description="留空保留原密钥",
                            children=ui.input_password("provider_key", None, placeholder="sk-..."),
                        ),
                        class_="settings-col",
                    ),
                    class_="settings-grid-2",
                ),
                settings_row(
                    "服务地址", None,
                    description="HTTP 地址会被明文传输",
                    children=ui.input_text(
                        "provider_url", None,
                        value=str(draft.get("baseUrl") or ""),
                        placeholder="https://api.example.com/v1",
                    ),
                ),
                settings_row(
                    "模型定义", None,
                    description='JSON 数组，例如 [{"id": "gpt-5", "contextWindow": 200000}]',
                    children=ui.input_text_area(
                        "provider_models", None,
                        value=json.dumps(draft_models, ensure_ascii=False, indent=2),
                        rows=10,
                    ),
                ),
                ui.div(
                    ui.tags.button(
                        ui.tags.i(class_="bi bi-arrow-left"),
                        ui.tags.span("返回列表"),
                        type="button", class_="settings-link-btn",
                        onclick="Shiny.setInputValue('provider_cancel', Math.random(), {priority: 'event'})",
                    ),
                    action_button("save_provider", "保存服务商", "nb-modal-btn nb-modal-btn-primary"),
                    class_="settings-card-footer",
                ),
                class_="settings-card",
            )

        return ui.div(
            ui.div(
                ui.div(
                    ui.div("设置", class_="settings-sheet-title"),
                    ui.tags.button(
                        ui.tags.i(class_="bi bi-x-lg"),
                        type="button",
                        class_="settings-sheet-close",
                        onclick="Shiny.setInputValue('cancel_settings', Math.random(), {priority: 'event'})",
                    ),
                    class_="settings-sheet-head",
                ),
                ui.div(
                    ui.div(
                        ui.div("运行器", class_="settings-block-title"),
                        ui.div(
                            settings_row(
                                "当前平台",
                                ui.span(describe_platform(), class_="settings-mono"),
                                description="决定「自动」时加载哪个可执行文件",
                            ),
                            settings_row(
                                "运行器",
                                ui.input_select(
                                    "settings_runner", None,
                                    choices=runner_options, selected=runner_choice(),
                                ),
                            ),
                            settings_row(
                                "状态", runner_state,
                                description=runner_hint or f"已加载 {pirust_config.BINARY.name}",
                            ),
                            class_="settings-card",
                        ),
                        class_="settings-block",
                    ),
                    ui.div(
                        # 浏览态自带「模型服务商（N）」标题行；表单态才需要独立标题
                        (ui.div("模型服务商", class_="settings-block-title") if mode != "browse" else None),
                        provider_card,
                        class_="settings-block",
                    ),
                    class_="settings-sheet-body",
                ),
                ui.div(
                    ui.tags.span(settings_save_status.get(), class_="settings-status"),
                    action_button("cancel_settings", "关闭"),
                    action_button("save_defaults", "保存默认设置", "nb-modal-btn nb-modal-btn-primary"),
                    class_="settings-sheet-footer",
                ),
                class_="settings-sheet",
                onclick="event.stopPropagation()",
            ),
            class_=f"nb-modal settings-panel{active}",
            onclick="Shiny.setInputValue('cancel_settings', Math.random(), {{priority: 'event'}})",
        )

    @reactive.effect
    @reactive.event(input.provider_edit)
    def track_provider() -> None:
        # settings_panel 自身不要读 provider_edit（会形成循环依赖），由这里中转
        provider_selected.set(str(input.provider_edit() or ""))

    @reactive.effect
    @reactive.event(input.provider_edit)
    def edit_provider() -> None:
        name = str(input.provider_edit() or "")
        provider = models.providers().get(name, {})
        ui.update_text("provider_id", value=name, session=session)
        ui.update_text("provider_url", value=str(provider.get("baseUrl") or ""), session=session)
        ui.update_select("provider_api", selected=str(provider.get("api") or "openai-completions"), session=session)
        ui.update_text_area(
            "provider_models",
            value=json.dumps(provider.get("models") or [{"id": "模型标识"}], ensure_ascii=False, indent=2),
            session=session,
        )

    @reactive.effect
    @reactive.event(input.fork_thread)
    async def fork_thread() -> None:
        sid = read_reactive(active_sid)
        if not sid or sid.startswith("draft:"):
            sidebar_list_status.set("请先打开一个有历史的会话")
            return
        if runtime.is_generating(sid):
            sidebar_list_status.set("请在当前回合结束后分叉")
            return
        try:
            source = history.get(native_thread_id(sid))
            branch, _ = await asyncio.to_thread(history.fork, source, None)
        except Exception as exc:
            sidebar_list_status.set(f"分叉失败：{exc}")
            return
        refresh_threads_sync()
        await activate_thread(provider_sid("pi-rust", branch.id))
        sidebar_list_status.set("已从末尾创建分叉")

    def _persist_uploads(thread_key: str, uploads: list[dict]) -> list[dict]:
        safe_key = "".join(c if c.isalnum() or c in "-_" else "_" for c in thread_key)[:80] or "thread"
        target_dir = ATTACHMENTS / safe_key
        target_dir.mkdir(parents=True, exist_ok=True)
        out: list[dict] = []
        for upload in uploads:
            source = Path(upload["datapath"])
            name = Path(str(upload.get("name") or "file")).name[:200]
            suffix = Path(name).suffix.lower()
            is_image = attachments_util.validate(source, suffix)
            dest = target_dir / f"{uuid.uuid4().hex}{suffix}"
            dest.write_bytes(source.read_bytes())
            out.append({
                "name": name,
                "path": str(dest),
                "kind": "image" if is_image else "file",
            })
        return out

    def close_runtime() -> None:
        for task in list(runtime.task_cache.values()):
            if hasattr(task, "cancel") and not task.done():
                task.cancel()
        for service in list(runtime.service_cache.values()):
            close = getattr(service, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
        runtime.close_all()

    session.on_ended(close_runtime)

    async def boot() -> None:
        try:
            await push_model_catalog()
        except Exception:
            pass
        try:
            refresh_threads_sync()
        except Exception as exc:
            sidebar_list_status.set(f"读取会话失败：{exc}")
        hint = binary_problem()
        if hint:
            sidebar_list_status.set(hint)
        touch_sidebar()

    session.on_flushed(boot)


app = App(build_app_ui(CONFIG), server, static_assets=ASSET_DIR)
