"""渲染层：聊天条目模型 + HTML 生成。

条目是渲染层的唯一输入，kind 只有三种：chat / process / notice。
HTML 是渲染层的唯一输出，前端 chat_renderer.js 只认六种动作：
hydrate / append / token / finalize / remove / switch。
"""

import html
import json
import math
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from difflib import unified_diff
from pathlib import Path
from typing import Any

from .agent import RuntimePool
from .icons import icon_svg_html

_HTML_DOC_RE = re.compile(
    r"(?is)<\s*(?:!doctype|html|head|body|style|script|iframe|svg|canvas|meta|link)\b"
)
_HTML_BLOCK_RE = re.compile(
    r"(?is)^\s*<\s*[a-zA-Z][\w:-]*\b[\s\S]*</\s*[a-zA-Z][\w:-]*\s*>\s*$"
)
_HTML_FENCE_RE = re.compile(r"(?is)^\s*```(?:html)?\s*\n(?P<body>[\s\S]*?)\n```\s*$")
_CODE_FENCE_RE = re.compile(
    r"(?is)```(?P<lang>[A-Za-z0-9_+-]*)\s*\n(?P<body>[\s\S]*?)\n```"
)
_CODE_LANG_ALIASES = {
    **dict.fromkeys(("text", "txt", "plain", "plaintext"), "Text"),
    **dict.fromkeys(("powershell", "ps1", "pwsh"), "PowerShell"),
    **dict.fromkeys(("bash", "sh", "shell", "zsh"), "Shell"),
    **dict.fromkeys(("cmd", "bat", "batch"), "CMD"),
    **dict.fromkeys(("js", "javascript"), "JavaScript"),
    **dict.fromkeys(("py", "python"), "Python"),
    **dict.fromkeys(("md", "markdown"), "Markdown"),
    **dict(
        zip(
            (
                "json",
                "jsonl",
                "yaml",
                "yml",
                "toml",
                "xml",
                "css",
                "sql",
                "csv",
                "tsv",
                "ini",
                "diff",
                "patch",
                "docker",
                "dockerfile",
            ),
            (
                "JSON",
                "JSONL",
                "YAML",
                "YAML",
                "TOML",
                "XML",
                "CSS",
                "SQL",
                "CSV",
                "TSV",
                "INI",
                "Diff",
                "Patch",
                "Dockerfile",
                "Dockerfile",
            ),
            strict=True,
        )
    ),
    "c": "C",
    "cpp": "C++",
    "c++": "C++",
    "go": "Go",
    "java": "Java",
    "jsx": "JSX",
    "make": "Makefile",
    "makefile": "Makefile",
    "r": "R",
    "rb": "Ruby",
    "rs": "Rust",
    "ruby": "Ruby",
    "rust": "Rust",
    "ts": "TypeScript",
    "tsx": "TSX",
}
_ANSI_RE = re.compile(chr(27) + r"\[[0-9;?]*[A-Za-z]")
_WRITE_TOOLS = {
    "write",
    "edit",
    "multiedit",
    "apply_patch",
    "patch",
    "create_file",
    "str_replace",
}
_PATH_KEYS = ("path", "file_path", "filePath", "file", "target")
_PROCESS_NOISE_LINES = {
    "item.command.outputDelta",
    "item.fileChange.outputDelta",
}
_PREVIEW_SCROLLBAR_CSS = (
    "html,body,*{scrollbar-width:thin;scrollbar-color:rgba(15,23,42,0.28) transparent;}"
    "*::-webkit-scrollbar{width:10px;height:10px;}"
    "*::-webkit-scrollbar-track,*::-webkit-scrollbar-corner{background:transparent !important;}"
    "*::-webkit-scrollbar-thumb{background:rgba(15,23,42,0.22);border-radius:999px;border:2px solid transparent;background-clip:content-box;}"
    "*::-webkit-scrollbar-thumb:hover{background:rgba(15,23,42,0.34);}"
)


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def now_epoch() -> float:
    return datetime.now(timezone.utc).timestamp()


def _parse_timestamp_seconds(value: object) -> float | None:
    # 功能：把 Codex JSONL 时间戳转换为秒级时间。
    text = str(value or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text).timestamp()
    except ValueError:
        return None


def text_entry(
    role: str,
    content: str,
    timestamp: str = "",
    turn_id: object | None = None,
    phase: str = "",
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "kind": "chat",
        "role": str(role or "assistant"),
        "content": str(content or ""),
    }
    if timestamp:
        entry["timestamp"] = str(timestamp)
    if turn_id not in (None, ""):
        entry["turn_id"] = str(turn_id)
    if phase:
        entry["phase"] = str(phase)
    return entry


def process_step(
    kind: str, content: str, name: str = "", detail: dict[str, Any] | None = None
) -> dict[str, Any]:
    # 功能：生成过程步骤，并过滤纯 SDK 事件名噪音。
    text = str(content or "").strip()
    if text in _PROCESS_NOISE_LINES:
        return {}
    step: dict[str, Any] = {
        "kind": str(kind or "progress").strip() or "progress",
        "content": text,
    }
    if name:
        step["name"] = str(name)
    if detail:
        step["detail"] = detail
    return step


def find_process_entry(
    entries: list[dict[str, Any]], turn_id: object
) -> dict[str, Any] | None:
    # 功能：查找当前连续过程段，遇到聊天消息即停止，避免跨 message 合并工具事件。
    key = str(turn_id)
    for entry in reversed(entries):
        if entry.get("kind") == "process" and str(entry.get("turn_id") or "") == key:
            return entry
        if str(entry.get("kind") or "chat") != "process":
            return None
    return None


def append_process_step(
    entries: list[dict[str, Any]],
    turn_id: object,
    step: dict[str, str],
    *,
    open: bool = False,
    settled: bool = True,
    timestamp: float | None = None,
    track_time: bool = True,
) -> dict[str, Any] | None:
    if not str(step.get("content") or "").strip():
        return None
    current_time = timestamp if timestamp is not None else now_epoch()
    entry = find_process_entry(entries, turn_id)
    if entry is None:
        entry = {
            "kind": "process",
            "turn_id": str(turn_id),
            "steps": [],
            "open": bool(open),
            "settled": bool(settled),
        }
        if track_time:
            entry["started_at"] = current_time
        entries.append(entry)
    entry.setdefault("steps", []).append(step)
    entry["open"] = bool(open)
    entry["settled"] = bool(settled)
    if track_time:
        entry["updated_at"] = current_time
    return entry


def normalize_messages(raw: list[dict[str, Any]]) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "")
        text = str(item.get("text") or item.get("content") or "")
        if role in {"user", "assistant"} and text.strip():
            entries.append(
                text_entry(
                    role,
                    text,
                    str(item.get("timestamp") or ""),
                    item.get("turn_id"),
                    str(item.get("phase") or ""),
                )
            )
            if item.get("entry_id"):
                entries[-1]["entry_id"] = str(item["entry_id"])
            continue
        if str(item.get("type") or "") == "process_step":
            step_ts = _parse_timestamp_seconds(item.get("timestamp"))
            step = process_step(
                str(item.get("process_kind") or "progress"),
                str(item.get("content") or text or ""),
                str(item.get("name") or ""),
            )
            append_process_step(
                entries,
                item.get("turn_id") or item.get("id") or f"process-{len(entries)}",
                step,
                open=False,
                settled=True,
                timestamp=step_ts,
                track_time=step_ts is not None,
            )
    return entries


def _escape_text(text: object) -> str:
    return html.escape(str(text or "")).replace("\n", "<br>")


def _render_markdown_code_blocks(text: str) -> str:
    # 功能：渲染非 HTML fenced code，保留 HTML 预览链路独立处理。
    raw = str(text or "")
    parts: list[str] = []
    last = 0
    rendered = False
    for match in _CODE_FENCE_RE.finditer(raw):
        lang = str(match.group("lang") or "").strip().lower()
        label = _CODE_LANG_ALIASES.get(lang)
        if not label:
            continue
        if match.start() > last:
            parts.append(_escape_text(raw[last : match.start()]))
        code = match.group("body") or ""
        parts.append(
            '<div class="nb-code-block">'
            f'<div class="nb-code-head"><span>{html.escape(label)}</span></div>'
            f"<pre><code>{html.escape(code)}</code></pre>"
            "</div>"
        )
        last = match.end()
        rendered = True
    if not rendered:
        return _escape_text(raw)
    if last < len(raw):
        parts.append(_escape_text(raw[last:]))
    return "".join(parts)


def _looks_like_html_preview(text: str) -> bool:
    raw = str(text or "").strip()
    if not raw or "```" in raw:
        return False
    return bool(_HTML_DOC_RE.search(raw) or _HTML_BLOCK_RE.match(raw))


# 提取可用于 iframe 预览的 HTML 源码
def _html_preview_source(text: str) -> str:
    raw = str(text or "").strip()
    if not raw:
        return ""
    match = _HTML_FENCE_RE.match(raw)
    if match:
        raw = match.group("body").strip()
    return raw if (_HTML_DOC_RE.search(raw) or _HTML_BLOCK_RE.match(raw)) else ""


def _inject_preview_scrollbar_css(srcdoc: str) -> str:
    style = f"<style>{_PREVIEW_SCROLLBAR_CSS}</style>"
    patched = re.sub(r"(?is)</head>", style + "</head>", str(srcdoc or ""), count=1)
    return patched if patched != srcdoc else style + str(srcdoc or "")


def _build_html_preview(text: str) -> str:
    raw = str(text or "").strip()
    if _HTML_DOC_RE.search(raw):
        srcdoc = _inject_preview_scrollbar_css(raw)
    else:
        srcdoc = (
            '<!DOCTYPE html><html lang="zh-CN"><head>'
            '<meta charset="UTF-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            "<style>"
            "html,body{margin:0;padding:0;background:#fff;color:#222833;font-family:Inter,Segoe UI,Arial,sans-serif;}"
            "body{padding:12px;box-sizing:border-box;}*,*::before,*::after{box-sizing:border-box;}"
            "a{color:#2563eb;}button,input,textarea,select{font:inherit;}"
            f"{_PREVIEW_SCROLLBAR_CSS}"
            "</style></head><body>"
            f"{raw}"
            "</body></html>"
        )
    return (
        '<div class="nb-html-preview">'
        '<div class="nb-html-preview-meta">HTML Preview</div>'
        f'<iframe class="nb-html-preview-frame" sandbox="allow-scripts" '
        f'referrerpolicy="no-referrer" loading="lazy" srcdoc="{html.escape(srcdoc, quote=True)}"></iframe>'
        "</div>"
    )


def _format_timestamp(timestamp: object) -> str:
    text = str(timestamp or "").strip()
    if len(text) >= 16:
        return f"{text[:10]} {text[11:16]}"
    return ""


def _format_elapsed(seconds: float) -> str:
    total = max(0, _whole(seconds))
    minutes, rest = divmod(total, 60)
    if minutes:
        return f"{minutes}m {rest:02d}s"
    return f"{rest}s"


def _num(value: object, default: float = 0.0) -> float:
    try:
        return float(str(value))
    except (TypeError, ValueError):
        return default


def _whole(value: object) -> int:
    number = _num(value)
    return math.trunc(number) if math.isfinite(number) else 0


def plain_text(value: object, limit: int = 6000) -> str:
    """去掉终端的 ANSI 控制序列，只留可读文本。"""
    return _ANSI_RE.sub("", str(value or ""))[:limit]


def written_files(entries: list[dict[str, Any]]) -> list[str]:
    """从本轮的 write/edit 工具调用里取写入路径（不扫正文）。"""
    found: list[str] = []
    for entry in entries:
        if str(entry.get("kind") or "chat") != "process":
            continue
        for step in entry.get("steps") or []:
            if str(step.get("kind") or "") != "tool":
                continue
            if str(step.get("name") or "").lower() not in _WRITE_TOOLS:
                continue
            detail = step.get("detail")
            if not isinstance(detail, dict) or detail.get("status") != "done":
                continue
            args = detail.get("args")
            if not isinstance(args, dict):
                continue
            for key in _PATH_KEYS:
                value = args.get(key)
                if isinstance(value, str) and value.strip():
                    if value.strip() not in found:
                        found.append(value.strip())
                    break
    return found


def _render_tool_step(step: dict[str, Any]) -> str:
    raw_detail = step.get("detail")
    detail: dict[str, Any] = raw_detail if isinstance(raw_detail, dict) else {}
    name = str(step.get("name") or "Tool")
    status = str(detail.get("status") or "pending")
    elapsed = detail.get("elapsed")
    summary = plain_text(step.get("content") or "", 200).splitlines()
    headline = summary[0] if summary else ""
    args = detail.get("args")
    args_text = ""
    if isinstance(args, dict):
        command = args.get("command") or args.get("cmd")
        args_text = plain_text(
            command
            if isinstance(command, str)
            else json.dumps(args, ensure_ascii=False, indent=2),
            4000,
        )
    elif isinstance(args, str):
        args_text = plain_text(args, 4000)
    result = plain_text(detail.get("result") or "", 8000)
    status_label = {"done": "完成", "error": "失败", "pending": "执行中"}.get(
        status, status
    )
    meta = []
    if elapsed is not None:
        meta.append(f"{_num(elapsed):.1f}s")
    meta_html = (
        f'<span class="nb-tool-elapsed">{" · ".join(meta)}</span>' if meta else ""
    )
    blocks = []
    if isinstance(args, dict):
        before, after = args.get("oldText"), args.get("newText")
        if isinstance(before, str) and isinstance(after, str):
            difference = "\n".join(
                unified_diff(
                    before[:16000].splitlines(),
                    after[:16000].splitlines(),
                    fromfile="修改前",
                    tofile="修改后",
                    lineterm="",
                )
            )
            if difference:
                blocks.append(
                    f'<pre class="nb-tool-output">{html.escape(difference)}</pre>'
                )
    if args_text:
        blocks.append(f'<pre class="nb-tool-args">{html.escape(args_text)}</pre>')
    if result:
        blocks.append(f'<pre class="nb-tool-output">{html.escape(result)}</pre>')
    body = (
        (
            '<details class="nb-tool-more"><summary>参数与输出</summary>'
            f"{''.join(blocks)}</details>"
        )
        if blocks
        else ""
    )
    return (
        f'<div class="nb-tool nb-tool-{html.escape(status)}">'
        '<div class="nb-tool-head">'
        f'<span class="nb-tool-name">{html.escape(name)}</span>'
        f'<span class="nb-tool-summary">{html.escape(headline)}</span>'
        f'<span class="nb-tool-status is-{html.escape(status)}">{html.escape(status_label)}</span>'
        f"{meta_html}"
        "</div>"
        f"{body}"
        "</div>"
    )


def _render_written_files(files: list[str]) -> str:
    if not files:
        return ""
    chips = "".join(
        f'<button type="button" class="nb-written-chip" data-workspace-file="{html.escape(path, quote=True)}"'
        f' title="{html.escape(path, quote=True)}">{html.escape(Path(path).name or path)}</button>'
        for path in files
    )
    return (
        '<div class="nb-written"><span class="nb-written-label">本轮写入</span>'
        f"{chips}</div>"
    )


def _render_process(entry: dict[str, Any]) -> str:
    declared = entry.get("steps")
    raw_steps: list[dict[str, Any]] = declared if isinstance(declared, list) else []
    steps = [
        step
        for step in raw_steps
        if str(step.get("content") or "").strip() not in _PROCESS_NOISE_LINES
    ]
    if not steps:
        return ""
    tool_count = sum(1 for step in steps if str(step.get("kind") or "") == "tool")
    summary = (
        f"已运行 {tool_count} 条命令" if tool_count else f"已处理 {len(steps)} 个事件"
    )
    settled = bool(entry.get("settled", True))
    started_at = entry.get("started_at")
    state_cls = " is-live" if not settled else " is-settled"
    time_attr = (
        f' data-started-at="{_num(started_at):.3f}"'
        if isinstance(started_at, (int, float))
        else ""
    )
    parts: list[str] = []
    for step in steps:
        step_kind = str(step.get("kind") or "progress")
        if step_kind == "tool" and isinstance(step.get("detail"), dict):
            parts.append(_render_tool_step(step))
            continue
        label = {
            "thinking": "Thinking",
            "tool": str(step.get("name") or "Tool"),
            "progress": "Progress",
        }.get(step_kind, step_kind.title())
        parts.append(
            f'<div class="nb-process-step nb-process-step-{html.escape(step_kind)}">'
            f'<div class="nb-process-step-label">{html.escape(label)}</div>'
            f'<div class="nb-process-step-body">{_escape_text(step.get("content") or "")}</div>'
            "</div>"
        )
    turn_id = html.escape(str(entry.get("turn_id") or ""))
    return (
        f'<article class="nb-msg nb-msg-process" data-turn-id="{turn_id}">'
        f'<details class="nb-process-card{state_cls}"{time_attr}>'
        '<summary class="nb-process-summary">'
        '<span class="nb-process-icon">⌘</span>'
        f'<span class="nb-process-count">{html.escape(summary)}</span>'
        '<span class="nb-process-chevron">›</span>'
        "</summary>"
        f'<div class="nb-process-body">{"".join(parts)}</div>'
        "</details>"
        "</article>"
    )


def _render_chat(entry: dict[str, Any]) -> str:
    # 功能：渲染单条用户或助手消息。
    role = str(entry.get("role") or "assistant")
    phase = str(entry.get("phase") or "")
    label = "User" if role == "user" else "Assistant"
    timestamp = _format_timestamp(entry.get("timestamp") or "")
    timestamp_html = (
        f'<span class="nb-msg-ts">{html.escape(timestamp)}</span>' if timestamp else ""
    )
    data_attrs = ""
    if entry.get("entry_id"):
        data_attrs += (
            f' data-entry-id="{html.escape(str(entry["entry_id"]), quote=True)}"'
        )
    if entry.get("turn_id") not in (None, ""):
        data_attrs += f' data-turn-id="{html.escape(str(entry.get("turn_id")))}"'
    content = str(entry.get("content") or "")
    preview_source = _html_preview_source(content) if role == "assistant" else ""
    body_html = (
        _build_html_preview(preview_source)
        if preview_source
        else _render_markdown_code_blocks(content)
    )
    copy_button = ""
    if role == "user" or phase == "final_answer":
        copy_button = (
            '<button class="nb-msg-copy" type="button" title="Copy" aria-label="Copy message" '
            f'data-chat-copy="{html.escape(content, quote=True)}">'
            f"{icon_svg_html('copy')}"
            "</button>"
        )
    return (
        f'<article class="nb-msg nb-msg-{html.escape(role)}"{data_attrs}>'
        f'<div class="nb-msg-meta"><span>{html.escape(label)}</span>{timestamp_html}</div>'
        f'<div class="nb-msg-body">{body_html}</div>'
        f"{copy_button}"
        "</article>"
    )


def _turn_activity_meta(process_entries: list[dict[str, Any]]) -> tuple[bool, str]:
    # 功能：计算 turn 过程区的运行状态和耗时文案。
    settled = True
    started_at: float | None = None
    ended_at: float | None = None
    for entry in process_entries:
        settled = settled and bool(entry.get("settled", True))
        if isinstance(entry.get("started_at"), (int, float)):
            value = _num(entry["started_at"])
            started_at = value if started_at is None else min(started_at, value)
        end_value = entry.get("settled_at") or entry.get("updated_at")
        if isinstance(end_value, (int, float)):
            ended_at = (
                _num(end_value) if ended_at is None else max(ended_at, _num(end_value))
            )
    elapsed = ""
    if isinstance(started_at, (int, float)) and isinstance(ended_at, (int, float)):
        elapsed = _format_elapsed(_num(ended_at) - _num(started_at))
    return settled, elapsed


def _render_turn_timeline_entry(entry: dict[str, Any]) -> str:
    # 功能：渲染 turn 过程区内的单个事件。
    if str(entry.get("kind") or "chat") == "process":
        return _render_process(entry)
    return _render_chat(entry)


def _render_turn_card(
    turn_id: str,
    process_entries: list[dict[str, Any]],
    content_html: str,
    *,
    live: bool,
) -> str:
    # 功能：渲染 turn 总折叠条，running 展开，settled 默认折叠。
    if not content_html:
        return ""
    settled, elapsed = _turn_activity_meta(process_entries)
    if live:
        state_text = "正在处理" + (f" {elapsed}" if elapsed else "")
    else:
        state_text = "已处理" + (f" {elapsed}" if elapsed else "")
    open_attr = " open" if live else ""
    live_cls = " is-live" if live or not settled else " is-settled"
    return (
        f'<details class="nb-turn-card{live_cls}" data-turn-id="{html.escape(turn_id)}"{open_attr}>'
        '<summary class="nb-turn-summary">'
        f'<span class="nb-turn-state">{html.escape(state_text)}</span>'
        '<span class="nb-turn-chevron">›</span>'
        "</summary>"
        f'<div class="nb-turn-body">{content_html}</div>'
        "</details>"
    )


def _render_turn(turn_id: str, entries: list[dict[str, Any]]) -> str:
    # 功能：按事件态渲染 turn；running 展开事件流，final 后折叠中间事件并外显最终回答。
    process_entries = [
        entry for entry in entries if str(entry.get("kind") or "chat") == "process"
    ]
    chat_entries = [
        entry for entry in entries if str(entry.get("kind") or "chat") != "process"
    ]
    final_entries = [
        entry
        for entry in chat_entries
        if str(entry.get("role") or "") == "assistant"
        and str(entry.get("phase") or "") == "final_answer"
    ]
    user_entries = [
        entry for entry in chat_entries if str(entry.get("role") or "") == "user"
    ]
    if final_entries:
        final_entry = final_entries[-1]
        body = "".join(_render_chat(entry) for entry in user_entries)
        hidden_entries = [
            entry
            for entry in entries
            if entry is not final_entry and str(entry.get("role") or "") != "user"
        ]
        hidden_html = "".join(
            _render_turn_timeline_entry(entry) for entry in hidden_entries
        )
        body += _render_turn_card(turn_id, process_entries, hidden_html, live=False)
        body += _render_chat(final_entry)
        body += _render_written_files(written_files(entries))
    else:
        body_parts: list[str] = []
        event_parts: list[str] = []
        for entry in entries:
            if str(entry.get("role") or "") == "user":
                body_parts.append(_render_chat(entry))
                continue
            event_parts.append(_render_turn_timeline_entry(entry))
        body_parts.append(
            _render_turn_card(turn_id, process_entries, "".join(event_parts), live=True)
        )
        body = "".join(body_parts)
    if not body:
        return ""
    return f'<section class="nb-turn" data-turn-id="{html.escape(turn_id)}">{body}</section>'


def entry_to_html(entry: dict[str, Any]) -> str:
    kind = str(entry.get("kind") or "chat")
    if kind == "process":
        return _render_process(entry)
    return _render_chat(entry)


def entries_to_html(entries: list[dict[str, Any]]) -> str:
    if len(entries) <= 1:
        return "".join(entry_to_html(entry) for entry in entries)
    blocks: list[tuple[str, Any]] = []
    grouped: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        turn_id = str(entry.get("turn_id") or "")
        if not turn_id:
            blocks.append(("entry", entry))
            continue
        if turn_id not in grouped:
            grouped[turn_id] = []
            blocks.append(("turn", turn_id))
        grouped[turn_id].append(entry)
    parts: list[str] = []
    for kind, value in blocks:
        if kind == "turn":
            parts.append(_render_turn(str(value), grouped.get(str(value), [])))
        else:
            parts.append(entry_to_html(value))
    return "".join(parts)


@dataclass
class ThreadMeta:
    sid: str
    title: str
    cwd: str = ""
    source: str = "local"
    updated_at: str = ""
    parent_thread_id: str = ""
    agent_nickname: str = ""
    agent_role: str = ""
    source_kind: str = ""
    provider: str = "pi-rust"


class ChatRuntime:
    def __init__(self) -> None:
        self.message_cache: dict[str, list[dict[str, Any]]] = {}
        self.pool = RuntimePool()
        self.task_cache: dict[str, Any] = {}
        self.subagent_watch_cache: dict[str, Any] = {}
        self.thread_meta: dict[str, ThreadMeta] = {}
        self.loaded_sessions: set[str] = set()
        self.loading_sessions: set[str] = set()
        self.generating_sessions: set[str] = set()
        self.streamed_sessions: set[str] = set()

    def close_all(self) -> None:
        for task in list(self.task_cache.values()):
            if hasattr(task, "cancel") and not task.done():
                task.cancel()
        for task in list(self.subagent_watch_cache.values()):
            if hasattr(task, "cancel") and not task.done():
                task.cancel()
        self.pool.close()
        self.task_cache.clear()
        self.subagent_watch_cache.clear()
        self.loading_sessions.clear()
        self.generating_sessions.clear()
        self.streamed_sessions.clear()

    def set_meta(self, meta: ThreadMeta) -> None:
        if meta.sid:
            self.thread_meta[meta.sid] = meta

    def thread_title(self, sid: str, fallback: str = "New thread") -> str:
        meta = self.thread_meta.get(sid)
        return meta.title if meta and meta.title else fallback

    def is_loading(self, sid: str) -> bool:
        return sid in self.loading_sessions

    def is_generating(self, sid: str) -> bool:
        return sid in self.generating_sessions

    def mark_loading(self, sid: str) -> None:
        if sid:
            self.loading_sessions.add(sid)

    def unmark_loading(self, sid: str) -> None:
        if sid:
            self.loading_sessions.discard(sid)

    def mark_generating(self, sid: str) -> None:
        if sid:
            self.generating_sessions.add(sid)

    def unmark_generating(self, sid: str) -> None:
        if sid:
            self.generating_sessions.discard(sid)

    def load_history(self, sid: str, raw_messages: list[dict[str, Any]]) -> str:
        entries = normalize_messages(raw_messages)
        self.message_cache[sid] = entries
        self.loaded_sessions.add(sid)
        self.unmark_loading(sid)
        self.streamed_sessions.discard(sid)
        return entries_to_html(entries)

    def session_html(self, sid: str) -> str:
        return entries_to_html(self.message_cache.get(sid, []))

    def append_user_message(
        self, sid: str, text: str, turn_id: object | None = None
    ) -> str:
        # 功能：追加用户消息并标记所属 turn。
        entry = text_entry("user", text, now_text(), turn_id)
        self.message_cache.setdefault(sid, []).append(entry)
        return entries_to_html([entry])

    def append_assistant_token(
        self, sid: str, token: str, turn_id: object | None = None
    ) -> None:
        # 功能：追加流式助手 token，并保持同一 turn 的消息连续。
        if not token:
            return
        entries = self.message_cache.setdefault(sid, [])
        if (
            sid in self.streamed_sessions
            and entries
            and entries[-1].get("role") == "assistant"
        ):
            entries[-1]["content"] = f"{entries[-1].get('content') or ''}{token}"
            if turn_id not in (None, ""):
                entries[-1]["turn_id"] = str(turn_id)
            return
        entries.append(text_entry("assistant", token, now_text(), turn_id, "message"))
        self.streamed_sessions.add(sid)

    def finalize_assistant(
        self, sid: str, content: str, turn_id: object | None = None
    ) -> str:
        # 功能：写入最终助手消息，并标记为 final_answer。
        entries = self.message_cache.setdefault(sid, [])
        if (
            sid in self.streamed_sessions
            and entries
            and entries[-1].get("role") == "assistant"
        ):
            entries[-1]["content"] = content
            entries[-1]["phase"] = "final_answer"
            if turn_id not in (None, ""):
                entries[-1]["turn_id"] = str(turn_id)
        else:
            entries.append(
                text_entry("assistant", content, now_text(), turn_id, "final_answer")
            )
        self.streamed_sessions.discard(sid)
        return entries_to_html([entries[-1]])

    def append_process_event(
        self,
        sid: str,
        turn_id: object,
        kind: str,
        content: str,
        name: str = "",
        detail: dict[str, Any] | None = None,
    ) -> None:
        entries = self.message_cache.setdefault(sid, [])
        append_process_step(
            entries,
            turn_id,
            process_step(kind, content, name, detail),
            open=True,
            settled=False,
        )

    def attach_tool_result(
        self,
        sid: str,
        turn_id: object,
        name: str,
        text: str,
        *,
        is_error: bool = False,
        elapsed: float | None = None,
        call_id: str = "",
    ) -> None:
        """把工具结果挂到对应的未完成步骤。"""
        entries = self.message_cache.setdefault(sid, [])
        key = str(turn_id)
        for entry in reversed(entries):
            if entry.get("kind") != "process" or str(entry.get("turn_id") or "") != key:
                continue
            for step in reversed(entry.get("steps") or []):
                detail = step.get("detail")
                if step.get("kind") != "tool" or not isinstance(detail, dict):
                    continue
                if name and step.get("name") and step.get("name") != name:
                    continue
                if call_id and detail.get("id") != call_id:
                    continue
                if detail.get("status") != "pending":
                    continue
                detail["result"] = str(text or "")[:8000]
                detail["status"] = "error" if is_error else "done"
                if elapsed is not None:
                    detail["elapsed"] = round(_num(elapsed), 2)
                return

    def settle_process(self, sid: str, turn_id: object) -> None:
        # 功能：结束指定 turn 内所有过程段。
        entries = self.message_cache.setdefault(sid, [])
        key = str(turn_id)
        found = False
        for entry in reversed(entries):
            if (
                entry.get("kind") == "process"
                and str(entry.get("turn_id") or "") == key
            ):
                entry["settled"] = True
                entry["open"] = False
                entry["settled_at"] = now_epoch()
                found = True
        if found:
            return

    def drop_session(self, sid: str) -> None:
        # 功能：移除线程运行状态并释放对应 Agent 服务。
        self.message_cache.pop(sid, None)
        self.loaded_sessions.discard(sid)
        self.loading_sessions.discard(sid)
        self.generating_sessions.discard(sid)
        self.streamed_sessions.discard(sid)
        self.thread_meta.pop(sid, None)
        self.pool.drop(sid)
        task = self.task_cache.pop(sid, None)
        if task is not None and hasattr(task, "done") and not task.done():
            task.cancel()
        task = self.subagent_watch_cache.pop(sid, None)
        if task is not None and hasattr(task, "done") and not task.done():
            task.cancel()

    def migrate_session(self, old_sid: str, new_sid: str) -> None:
        if not old_sid or not new_sid or old_sid == new_sid:
            return
        old_entries = self.message_cache.pop(old_sid, [])
        if new_sid in self.message_cache:
            self.message_cache[new_sid].extend(old_entries)
        else:
            self.message_cache[new_sid] = old_entries
        self.loaded_sessions.discard(old_sid)
        self.loaded_sessions.add(new_sid)
        self.loading_sessions.discard(old_sid)
        if old_sid in self.generating_sessions:
            self.generating_sessions.discard(old_sid)
            self.generating_sessions.add(new_sid)
        if old_sid in self.streamed_sessions:
            self.streamed_sessions.discard(old_sid)
            self.streamed_sessions.add(new_sid)
        self.pool.transfer(old_sid, new_sid)
        task = self.task_cache.pop(old_sid, None)
        if task is not None:
            self.task_cache[new_sid] = task
        meta = self.thread_meta.pop(old_sid, None)
        if meta is not None and new_sid not in self.thread_meta:
            self.thread_meta[new_sid] = ThreadMeta(
                sid=new_sid,
                title=meta.title,
                cwd=meta.cwd,
                source=meta.source,
                updated_at=meta.updated_at,
                parent_thread_id=meta.parent_thread_id,
                agent_nickname=meta.agent_nickname,
                agent_role=meta.agent_role,
                source_kind=meta.source_kind,
                provider=meta.provider,
            )
