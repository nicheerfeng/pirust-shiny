"""渲染层：聊天条目模型 + HTML 生成。

条目是渲染层的唯一输入，kind 只有三种：chat / process / notice。
HTML 是渲染层的唯一输出，前端 trade_assistant_renderer.js 支持七种动作：
hydrate / append / token / process_patch / finalize / remove / switch。
"""

import html
import json
import math
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .agent import RuntimePool
from .api import attachment_url
from .icons import icon_svg_html
from .process_timeline import (
    build_turn_timeline,
    format_duration_zh,
    normalize_tool_category,
    parse_args_dict,
    split_inline_thinking,
)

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
_SKILL_MENTION_RE = re.compile(r"\[\$([A-Za-z0-9_.-]+)\]\(([^)\r\n]+)\)")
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
    "write_file",
    "create_file",
    "write_to_file",
    "save_file",
    "edit",
    "edit_file",
    "replace_file_content",
    "multi_replace_file_content",
    "multiedit",
    "apply_patch",
    "patch",
    "str_replace",
    "str_replace_editor",
}
_PATH_KEYS = ("path", "file_path", "filePath", "target_file", "TargetFile", "file", "target")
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
    # 功能：把 JSONL 时间戳或数字转换为秒级时间戳。
    if isinstance(value, (int, float)):
        num = float(value)
        return num / 1000.0 if num > 1e12 else num
    text = str(value or "").strip()
    if not text:
        return None
    try:
        num = float(text)
        return num / 1000.0 if num > 1e12 else num
    except ValueError:
        pass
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
    attachments: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "kind": "chat",
        "role": str(role or "assistant"),
        "content": str(content or ""),
    }
    if timestamp:
        entry["timestamp"] = str(timestamp)
        parsed = _parse_timestamp_seconds(timestamp)
        if parsed is not None:
            entry["ts_epoch"] = parsed
    if turn_id not in (None, ""):
        entry["turn_id"] = str(turn_id)
    if phase:
        entry["phase"] = str(phase)
    if attachments:
        entry["attachments"] = [dict(a) for a in attachments if isinstance(a, dict)]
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
    # 功能：查找当前 turn 的过程记录，跳过非交付类消息以支持同回合多步骤连续累计。
    key = str(turn_id)
    for entry in reversed(entries):
        if entry.get("kind") == "process" and str(entry.get("turn_id") or "") == key:
            return entry
        if str(entry.get("turn_id") or "") not in ("", key):
            return None
    return None


def append_process_step(
    entries: list[dict[str, Any]],
    turn_id: object,
    step: dict[str, Any],
    *,
    open: bool = False,
    settled: bool = True,
    timestamp: float | None = None,
    track_time: bool = True,
) -> dict[str, Any] | None:
    if not step or not (
        str(step.get("content") or "").strip() or step.get("kind") == "tool"
    ):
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
        attachments = (
            item.get("attachments") if isinstance(item.get("attachments"), list) else None
        )
        if role in {"user", "assistant"} and (text.strip() or attachments):
            entries.append(
                text_entry(
                    role,
                    text,
                    str(item.get("timestamp") or ""),
                    item.get("turn_id"),
                    str(item.get("phase") or ""),
                    attachments=attachments,
                )
            )
            if item.get("entry_id"):
                entries[-1]["entry_id"] = str(item["entry_id"])
            continue
        if str(item.get("type") or "") == "process_step":
            step_ts = _parse_timestamp_seconds(item.get("timestamp"))
            detail = item.get("detail")
            step = process_step(
                str(item.get("process_kind") or "progress"),
                str(item.get("content") or text or ""),
                str(item.get("name") or ""),
                detail if isinstance(detail, dict) else None,
            )
            end_ts = None
            if isinstance(detail, dict):
                end_ts = _parse_timestamp_seconds(detail.get("ended_timestamp"))
            append_process_step(
                entries,
                item.get("turn_id") or item.get("id") or f"process-{len(entries)}",
                step,
                open=False,
                settled=True,
                timestamp=end_ts if end_ts is not None else step_ts,
                track_time=(end_ts if end_ts is not None else step_ts) is not None,
            )
    return entries


def _render_skill_pill(name: str, path: str) -> str:
    safe_name = html.escape(name)
    safe_path = html.escape(path, quote=True)
    return (
        f'<button type="button" class="nb-skill-pill" '
        f'data-skill-path="{safe_path}" title="查看技能文档：{safe_path}">'
        f'{icon_svg_html("lightning-charge")}<span>${safe_name}</span>'
        "</button>"
    )


def _collapse_skill_text(text: object) -> str:
    return _SKILL_MENTION_RE.sub(lambda m: f"${m.group(1)}", str(text or ""))


def _escape_text(text: object) -> str:
    raw = str(text or "")
    parts: list[str] = []
    pos = 0
    for m in _SKILL_MENTION_RE.finditer(raw):
        if m.start() > pos:
            parts.append(html.escape(raw[pos : m.start()]).replace("\n", "<br>"))
        parts.append(_render_skill_pill(m.group(1), m.group(2).strip()))
        pos = m.end()
    if pos < len(raw):
        parts.append(html.escape(raw[pos:]).replace("\n", "<br>"))
    return "".join(parts)


def _render_markdown_code_blocks(text: str) -> str:
    # 功能：渲染纯文本 fenced code（用于用户消息与纯文本降级）。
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
        if "T" in text[:12]:
            return f"{text[:10]} {text[11:16]}"
        return f"{text[:10]} {text[11:16]}"
    return ""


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
    """从本轮的 write/edit 工具调用里取成功写入路径（不扫正文）。"""
    found: list[str] = []
    for entry in entries:
        if str(entry.get("kind") or "chat") != "process":
            continue
        for step in entry.get("steps") or []:
            if str(step.get("kind") or "") != "tool":
                continue
            name = str(step.get("name") or "").lower()
            if name not in _WRITE_TOOLS and normalize_tool_category(name) not in {
                "write",
                "edit",
            }:
                continue
            detail = step.get("detail")
            if not isinstance(detail, dict) or detail.get("status") != "done":
                continue
            args = parse_args_dict(detail.get("args"))
            if not args:
                continue
            for key in _PATH_KEYS:
                value = args.get(key)
                if isinstance(value, str) and value.strip():
                    clean = value.strip()
                    if clean not in found:
                        found.append(clean)
                    break
    return found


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


def _render_target_html(desc: dict[str, Any]) -> str:
    target = str(desc.get("target") or "").strip()
    meta = str(desc.get("meta") or "").strip()
    file_path = str(desc.get("file_path") or "").strip()
    full_title = str(desc.get("full_title") or target).strip()

    parts: list[str] = []
    if target:
        if file_path:
            parts.append(
                f'<button type="button" class="nb-step-file-link" '
                f'data-workspace-file="{html.escape(file_path, quote=True)}" '
                f'title="{html.escape(full_title, quote=True)}">'
                f"{html.escape(target)}</button>"
            )
        else:
            parts.append(
                f'<span class="nb-step-target" title="{html.escape(full_title, quote=True)}">'
                f"{html.escape(target)}</span>"
            )
    if meta:
        meta_cls = "nb-step-meta"
        if meta.startswith("(+"):
            meta_cls += " is-diff-count"
        parts.append(f'<span class="{meta_cls}">{html.escape(meta)}</span>')
    return "".join(parts)


def _render_tool_detail_block(desc: dict[str, Any]) -> str:
    blocks: list[str] = []
    diff_text = plain_text(desc.get("diff_text") or "", 2400)
    args_text = plain_text(desc.get("args_text") or "", 1000)
    result_text = plain_text(desc.get("result_text") or "", 1600)
    if diff_text.strip():
        blocks.append(f'<pre class="nb-step-diff">{html.escape(diff_text)}</pre>')
    if args_text.strip():
        blocks.append(f'<pre class="nb-step-args">{html.escape(args_text)}</pre>')
    if result_text.strip():
        blocks.append(f'<pre class="nb-step-output">{html.escape(result_text)}</pre>')
    if not blocks:
        return ""
    return f'<div class="nb-step-detail">{"".join(blocks)}</div>'


def _step_icon_html(kind: str, category: str = "") -> str:
    if kind == "thinking":
        return icon_svg_html("pencil")
    if kind == "explore" or category in {"read", "search", "list"}:
        return icon_svg_html("file-earmark-text")
    if category in {"edit", "write"}:
        return icon_svg_html("pencil")
    if category == "command":
        return icon_svg_html("file-earmark-code")
    if kind == "narrative":
        return icon_svg_html("file-earmark-text")
    return icon_svg_html("file-earmark")


def _render_tool_row(desc: dict[str, Any], *, inside_explore: bool = False) -> str:
    status = str(desc.get("status") or "done")
    status_label = str(desc.get("status_label") or "已完成")
    verb = str(desc.get("verb") or "工具")
    step_id = html.escape(str(desc.get("step_id") or desc.get("id") or ""))
    icon_html = _step_icon_html("tool", str(desc.get("category") or ""))
    target_html = _render_target_html(desc)

    recovered_html = (
        '<span class="nb-step-recovered">已恢复</span>'
        if desc.get("recovered")
        else ""
    )
    elapsed = desc.get("elapsed")
    elapsed_html = (
        f'<span class="nb-step-elapsed">{elapsed:.2f}s</span>'
        if isinstance(elapsed, (int, float))
        else ""
    )

    row_head = (
        f'<span class="nb-step-icon">{icon_html}</span>'
        f'<span class="nb-step-status is-{html.escape(status)}">{html.escape(status_label)}</span>'
        '<span class="nb-step-dot">·</span>'
        f'<span class="nb-step-verb">{html.escape(verb)}</span>'
        + ('<span class="nb-step-dot">·</span>' if target_html else "")
        + target_html
        + recovered_html
        + elapsed_html
    )

    detail_html = _render_tool_detail_block(desc)
    row_cls = "nb-step-row nb-step-tool-row is-" + html.escape(status)
    if inside_explore:
        row_cls += " is-child"

    if detail_html:
        return (
            f'<details class="nb-step-tool" data-step-id="{step_id}">'
            f'<summary class="{row_cls}">{row_head}</summary>'
            f"{detail_html}"
            "</details>"
        )
    return f'<div class="{row_cls}" data-step-id="{step_id}">{row_head}</div>'


def _render_timeline_step(step: dict[str, Any]) -> str:
    kind = str(step.get("kind") or "notice")
    step_id = html.escape(str(step.get("step_id") or ""))

    if kind == "thinking":
        label = "思考中" if step.get("pending") else "已思考"
        preview = str(step.get("preview") or "")
        content = plain_text(step.get("content") or "", 2400)
        cls = "nb-step-row nb-step-thinking" + (
            " is-pending" if step.get("pending") else ""
        )
        return (
            f'<details class="nb-step-thinking-details" data-step-id="{step_id}">'
            f'<summary class="{cls}">'
            f'<span class="nb-step-icon">{_step_icon_html("thinking")}</span>'
            f'<span class="nb-step-status">{html.escape(label)}</span>'
            '<span class="nb-step-dot">·</span>'
            f'<span class="nb-step-preview">{html.escape(preview)}</span>'
            "</summary>"
            f'<div class="nb-step-thinking-body nb-md-body" data-md-pending="1">{html.escape(content)}</div>'
            "</details>"
        )

    if kind == "explore":
        label = str(step.get("label") or "已探索")
        summary = str(step.get("summary") or "")
        children_html = "".join(
            _render_tool_row(child, inside_explore=True)
            for child in (step.get("children") or [])
        )
        recovered_html = (
            '<span class="nb-step-recovered">已恢复</span>'
            if step.get("recovered")
            else ""
        )
        pending_cls = " is-pending" if step.get("pending") else ""
        return (
            f'<details class="nb-step-explore" data-step-id="{step_id}">'
            f'<summary class="nb-step-row nb-step-explore-summary{pending_cls}">'
            f'<span class="nb-step-icon">{_step_icon_html("explore")}</span>'
            f'<span class="nb-step-status">{html.escape(label)}</span>'
            '<span class="nb-step-dot">·</span>'
            f'<span class="nb-step-target">{html.escape(summary)}</span>'
            f"{recovered_html}"
            "</summary>"
            f'<div class="nb-explore-children">{children_html}</div>'
            "</details>"
        )

    if kind == "tool":
        return _render_tool_row(step)

    if kind == "narrative":
        content = str(step.get("content") or "")
        return (
            f'<div class="nb-step-row nb-step-narrative" data-step-id="{step_id}">'
            f'<span class="nb-step-icon">{_step_icon_html("narrative")}</span>'
            f'<div class="nb-step-narrative-body nb-md-body" data-md-pending="1">{html.escape(content)}</div>'
            "</div>"
        )

    label = str(step.get("label") or "提示")
    content = str(step.get("content") or "")
    return (
        f'<div class="nb-step-row nb-step-notice" data-step-id="{step_id}">'
        f'<span class="nb-step-icon">{_step_icon_html("notice")}</span>'
        f'<span class="nb-step-status">{html.escape(label)}</span>'
        '<span class="nb-step-dot">·</span>'
        f'<span class="nb-step-target">{html.escape(content)}</span>'
        "</div>"
    )


def _render_ticker_window(
    ticker_rows: list[dict[str, Any]], step_count: int
) -> str:
    if not ticker_rows:
        return ""
    lines: list[str] = []
    for row in ticker_rows:
        status = html.escape(str(row.get("status") or "done"))
        label = html.escape(str(row.get("label") or ""))
        text = html.escape(str(row.get("text") or ""))
        meta = html.escape(str(row.get("meta") or ""))
        text_part = f'<span class="nb-ticker-text">{text}</span>' if text else ""
        meta_part = f'<span class="nb-ticker-meta">{meta}</span>' if meta else ""
        sep = '<span class="nb-step-dot">·</span>' if text_part else ""
        lines.append(
            f'<div class="nb-ticker-row is-{status}">'
            f'<span class="nb-ticker-label">{label}</span>'
            f"{sep}{text_part}{meta_part}"
            "</div>"
        )
    expand_btn = (
        f'<button type="button" class="nb-ticker-expand" data-ticker-expand="1">'
        f"展开全部 {step_count} 步"
        "</button>"
        if step_count > 0
        else ""
    )
    return (
        '<div class="nb-ticker-shell">'
        f'<div class="nb-ticker-window">{"".join(lines)}</div>'
        f"{expand_btn}"
        "</div>"
    )


def _render_turn_process(
    turn_id: str,
    raw_steps: list[dict[str, Any]],
    *,
    live: bool,
    started_at: float | None,
    ended_at: float | None,
    compact: bool = False,
) -> str:
    timeline = build_turn_timeline(
        raw_steps,
        live=live,
        started_at=started_at,
        ended_at=ended_at,
        compact=compact_process,
    )
    if not timeline["steps"]:
        if not live:
            return ""
        started_attr = (
            f' data-started-at="{_num(started_at):.3f}"'
            if isinstance(started_at, (int, float))
            else ""
        )
        elapsed_text = format_duration_zh(
            max(0.0, now_epoch() - _num(started_at))
            if isinstance(started_at, (int, float))
            else 0.0
        )
        meta_wait = f"用时 {elapsed_text or '0秒'}"
        return (
            f'<div class="nb-turn-process is-live is-waiting" '
            f'data-turn-id="{html.escape(turn_id)}"{started_attr} '
            'data-step-count="0" data-tool-count="0">'
            '<div class="nb-turn-process-summary">'
            '<span class="nb-live-dot" aria-hidden="true"></span>'
            '<span class="nb-turn-status">等待响应</span>'
            f'<span class="nb-turn-meta" data-pr-timer-elapsed="1">{html.escape(meta_wait)}</span>'
            "</div>"
            "</div>"
        )

    status = str(timeline["status"] or "done")
    state_text = str(timeline["state_text"] or "已完成")
    meta_text = str(timeline["meta_text"] or "")
    started_attr = (
        f' data-started-at="{_num(started_at):.3f}"'
        if live and isinstance(started_at, (int, float))
        else ""
    )
    base_steps = int(timeline["step_count"] or 0)
    base_tools = int(timeline["tool_count"] or 0)
    dot_html = '<span class="nb-live-dot" aria-hidden="true"></span>' if live else ""
    chevron_html = f'<span class="nb-turn-chevron">{icon_svg_html("chevron-right")}</span>'

    # 较早的历史已结束回合仅渲染紧凑过程摘要，避免单会话数百条工具日志撑爆 WebSocket 帧上限。
    if compact and not live:
        return (
            f'<div class="nb-turn-process is-{html.escape(status)}" '
            f'data-turn-id="{html.escape(turn_id)}" '
            f'data-step-count="{base_steps}" data-tool-count="{base_tools}">'
            '<div class="nb-turn-process-summary">'
            f'<span class="nb-turn-status">{html.escape(state_text)}</span>'
            f'<span class="nb-turn-meta">{html.escape(meta_text)}</span>'
            "</div>"
            "</div>"
        )

    steps_html = "".join(_render_timeline_step(step) for step in timeline["steps"])
    ticker_html = (
        _render_ticker_window(timeline["ticker_rows"], base_steps) if live else ""
    )

    return (
        f'<div class="nb-turn-process is-{html.escape(status)}" '
        f'data-turn-id="{html.escape(turn_id)}"{started_attr} '
        f'data-step-count="{base_steps}" data-tool-count="{base_tools}">'
        '<details class="nb-turn-disclosure">'
        '<summary class="nb-turn-process-summary">'
        f"{chevron_html}"
        f"{dot_html}"
        f'<span class="nb-turn-status">{html.escape(state_text)}</span>'
        f'<span class="nb-turn-meta" data-pr-timer-elapsed="1">{html.escape(meta_text)}</span>'
        "</summary>"
        f'<div class="nb-timeline">{steps_html}</div>'
        "</details>"
        f"{ticker_html}"
        "</div>"
    )


def _render_process(entry: dict[str, Any]) -> str:
    # 独立单条 process entry 的兼容渲染入口。
    declared = entry.get("steps")
    raw_steps: list[dict[str, Any]] = declared if isinstance(declared, list) else []
    steps = [
        step
        for step in raw_steps
        if str(step.get("content") or "").strip() not in _PROCESS_NOISE_LINES
    ]
    if not steps:
        return ""
    settled = bool(entry.get("settled", True))
    started_at = (
        _num(entry.get("started_at"))
        if isinstance(entry.get("started_at"), (int, float))
        else None
    )
    end_raw = entry.get("settled_at") or entry.get("updated_at")
    ended_at = _num(end_raw) if isinstance(end_raw, (int, float)) else None
    return _render_turn_process(
        str(entry.get("turn_id") or ""),
        steps,
        live=not settled,
        started_at=started_at,
        ended_at=ended_at,
    )


def _render_user_attachments(
    attachments: list[dict[str, Any]],
) -> tuple[str, str]:
    """拆分用户消息的图片缩略图与普通文件芯片 HTML。"""
    img_nodes: list[str] = []
    file_nodes: list[str] = []
    for item in attachments:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "file")
        name = str(item.get("name") or "附件")
        raw_path = str(item.get("path") or "")
        if kind == "image":
            url = str(item.get("url") or "").strip() or attachment_url(raw_path)
            if url:
                safe_url = html.escape(url, quote=True)
                safe_name = html.escape(name, quote=True)
                img_nodes.append(
                    f'<button type="button" class="nb-user-img-btn" '
                    f'data-lightbox-src="{safe_url}" title="点击查看大图 · {safe_name}">'
                    f'<img src="{safe_url}" alt="{safe_name}" loading="lazy" />'
                    "</button>"
                )
            else:
                img_nodes.append(
                    f'<span class="nb-user-img-missing">{html.escape(name)}</span>'
                )
            continue
        file_nodes.append(
            f'<span class="nb-user-file-chip" title="{html.escape(raw_path or name, quote=True)}">'
            f"{html.escape(name)}"
            "</span>"
        )
    images_html = (
        f'<div class="nb-user-images">{"".join(img_nodes)}</div>' if img_nodes else ""
    )
    files_html = (
        f'<div class="nb-user-files">{"".join(file_nodes)}</div>' if file_nodes else ""
    )
    return images_html, files_html


def _render_chat(entry: dict[str, Any], *, is_last_user: bool = False) -> str:
    # 功能：渲染单条用户或助手交付消息；用户图片置于气泡上方、纯图不生成空文本气泡。
    role = str(entry.get("role") or "assistant")
    phase = str(entry.get("phase") or "")
    label = "User" if role == "user" else "Assistant"
    timestamp = _format_timestamp(entry.get("timestamp") or "")
    short_ts = timestamp[11:16] if len(timestamp) >= 16 else timestamp
    entry_id = str(entry.get("entry_id") or "")
    data_attrs = ""
    if entry_id:
        data_attrs += f' data-entry-id="{html.escape(entry_id, quote=True)}"'
    if entry.get("turn_id") not in (None, ""):
        data_attrs += f' data-turn-id="{html.escape(str(entry.get("turn_id")))}"'
    if role == "user" and is_last_user:
        data_attrs += ' data-is-last-user="1"'
    content = str(entry.get("content") or "")

    attachments = entry.get("attachments")
    images_html, files_html = (
        _render_user_attachments(attachments)
        if role == "user" and isinstance(attachments, list)
        else ("", "")
    )

    body_block = ""
    if role == "assistant":
        preview_source = _html_preview_source(content)
        if preview_source:
            body_block = f'<div class="nb-msg-body">{_build_html_preview(preview_source)}</div>'
        else:
            body_block = (
                f'<div class="nb-msg-body nb-md-body" data-md-pending="1">'
                f"{html.escape(content)}</div>"
            )
    elif content.strip():
        body_block = (
            f'<div class="nb-msg-body">{_render_markdown_code_blocks(content)}</div>'
        )

    action_items: list[str] = []
    if short_ts and (role == "user" or phase == "final_answer"):
        action_items.append(
            f'<span class="nb-msg-act-ts" title="{html.escape(timestamp, quote=True)}">{html.escape(short_ts)}</span>'
        )
    copy_payload = _collapse_skill_text(content) if role == "user" else content
    if copy_payload.strip() and (role == "user" or phase == "final_answer"):
        action_items.append(
            '<button class="nb-msg-act-btn nb-msg-copy" type="button" title="复制" aria-label="复制消息" '
            f'data-chat-copy="{html.escape(copy_payload, quote=True)}">'
            f'<span class="nb-act-ic-default">{icon_svg_html("copy")}</span>'
            f'<span class="nb-act-ic-done">{icon_svg_html("check2")}</span>'
            "</button>"
        )
    if role == "user" and is_last_user:
        action_items.append(
            '<button class="nb-msg-act-btn nb-msg-rollback" type="button" '
            'title="撤回最后一条消息并放入输入框修改" aria-label="撤回编辑" '
            f'data-chat-rollback="1" data-entry-id="{html.escape(entry_id, quote=True)}">'
            f"{icon_svg_html('arrow-return-left')}"
            "</button>"
        )
    if entry_id and (role == "user" or phase == "final_answer"):
        action_items.append(
            '<button class="nb-msg-act-btn nb-msg-fork" type="button" '
            'title="从这条消息分叉新线程" aria-label="从此消息分叉" '
            f'data-chat-fork="{html.escape(entry_id, quote=True)}" data-msg-role="{html.escape(role, quote=True)}">'
            f"{icon_svg_html('git')}"
            "</button>"
        )

    actions_html = (
        f'<div class="nb-msg-actions">{"".join(action_items)}</div>'
        if action_items
        else ""
    )
    meta_html = (
        f'<div class="nb-msg-meta"><span>{html.escape(label)}</span></div>'
        if role not in {"user", "assistant"}
        else ""
    )
    extra_cls = " is-media-only" if (role == "user" and not content.strip()) else ""
    return (
        f'<article class="nb-msg nb-msg-{html.escape(role)}{extra_cls}"{data_attrs}>'
        f"{meta_html}"
        f"{images_html}"
        f"{body_block}"
        f"{files_html}"
        f"{actions_html}"
        "</article>"
    )


def _turn_timing_bounds(
    entries: list[dict[str, Any]], process_entries: list[dict[str, Any]]
) -> tuple[bool, float | None, float | None]:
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
    for entry in entries:
        ts = entry.get("ts_epoch")
        if not isinstance(ts, (int, float)):
            ts = _parse_timestamp_seconds(entry.get("timestamp"))
        if isinstance(ts, (int, float)):
            started_at = ts if started_at is None else min(started_at, ts)
            ended_at = ts if ended_at is None else max(ended_at, ts)
    return settled, started_at, ended_at


def _collect_turn_raw_steps(
    turn_entries: list[dict[str, Any]], final_entry: dict[str, Any] | None
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """合并回合内的过程步骤，并将非交付类助手中间文本与句首 <think> 归入过程区。"""
    raw_steps: list[dict[str, Any]] = []
    cleaned_final = final_entry

    for entry in turn_entries:
        if entry is final_entry:
            raw_content = str(entry.get("content") or "")
            visible, inline_thinking = split_inline_thinking(raw_content)
            if inline_thinking:
                raw_steps.append({"kind": "thinking", "content": inline_thinking})
            cleaned_final = {**entry, "content": visible} if visible != raw_content else entry
            continue

        kind = str(entry.get("kind") or "chat")
        if kind == "process":
            for step in entry.get("steps") or []:
                if (
                    isinstance(step, dict)
                    and str(step.get("content") or "").strip() not in _PROCESS_NOISE_LINES
                ):
                    raw_steps.append(step)
            continue

        role = str(entry.get("role") or "")
        if role == "user":
            continue
        # 非最终答案的 assistant 消息作为叙事步骤留在时间线内
        msg_text = str(entry.get("content") or "").strip()
        if msg_text:
            raw_steps.append({"kind": "narrative", "content": msg_text})

    return raw_steps, cleaned_final


def _render_turn(
    turn_id: str,
    entries: list[dict[str, Any]],
    *,
    last_user_entry: dict[str, Any] | None = None,
    compact_process: bool = False,
) -> str:
    # 功能：按单一回合渲染 User -> Process Timeline(含 Live Ticker) -> Final Answer -> 本轮写入。
    process_entries = [
        entry for entry in entries if str(entry.get("kind") or "chat") == "process"
    ]
    user_entries = [
        entry
        for entry in entries
        if str(entry.get("kind") or "chat") != "process"
        and str(entry.get("role") or "") == "user"
    ]
    final_candidates = [
        entry
        for entry in entries
        if str(entry.get("kind") or "chat") != "process"
        and str(entry.get("role") or "") == "assistant"
        and str(entry.get("phase") or "") == "final_answer"
    ]
    final_entry = final_candidates[-1] if final_candidates else None
    settled, started_at, ended_at = _turn_timing_bounds(entries, process_entries)
    live = final_entry is None and not settled

    raw_steps, cleaned_final = _collect_turn_raw_steps(entries, final_entry)
    process_html = _render_turn_process(
        turn_id,
        raw_steps,
        live=live,
        started_at=started_at,
        ended_at=ended_at,
        compact=compact_process,
    )

    body_parts: list[str] = [
        _render_chat(entry, is_last_user=(entry is last_user_entry))
        for entry in user_entries
    ]
    if process_html:
        body_parts.append(process_html)
    if cleaned_final is not None and str(cleaned_final.get("content") or "").strip():
        body_parts.append(_render_chat(cleaned_final))
    elif not live:
        # 仅当无过程也无 final_answer 标记时兜底渲染普通助手消息
        fallback_assistant = [
            entry
            for entry in entries
            if str(entry.get("kind") or "chat") != "process"
            and str(entry.get("role") or "") == "assistant"
            and entry is not final_entry
        ]
        if fallback_assistant and not raw_steps:
            body_parts.append(_render_chat(fallback_assistant[-1]))

    if cleaned_final is not None or settled:
        body_parts.append(_render_written_files(written_files(entries)))

    body = "".join(body_parts)
    if not body:
        return ""
    return f'<section class="nb-turn" data-turn-id="{html.escape(turn_id)}">{body}</section>'


def entry_to_html(entry: dict[str, Any], *, is_last_user: bool = False) -> str:
    kind = str(entry.get("kind") or "chat")
    if kind == "process":
        return _render_process(entry)
    return _render_chat(entry, is_last_user=is_last_user)


def entries_to_html(entries: list[dict[str, Any]]) -> str:
    last_user_entry = next(
        (
            e
            for e in reversed(entries)
            if str(e.get("kind") or "chat") != "process"
            and str(e.get("role") or "") == "user"
        ),
        None,
    )
    if len(entries) <= 1:
        if entries and str(entries[0].get("turn_id") or ""):
            return _render_turn(
                str(entries[0].get("turn_id") or ""),
                entries,
                last_user_entry=last_user_entry,
            )
        return "".join(
            entry_to_html(entry, is_last_user=(entry is last_user_entry))
            for entry in entries
        )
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
    turn_blocks = [value for kind, value in blocks if kind == "turn"]
    keep_detail_turns = set(turn_blocks[-4:])
    parts: list[str] = []
    for kind, value in blocks:
        if kind == "turn":
            parts.append(
                _render_turn(
                    str(value),
                    grouped.get(str(value), []),
                    last_user_entry=last_user_entry,
                    compact_process=value not in keep_detail_turns,
                )
            )
        else:
            parts.append(
                entry_to_html(value, is_last_user=(value is last_user_entry))
            )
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

    # 仅渲染单个回合的 HTML（用于新回合增量 append，避免每次发送重传整段历史）。
    def turn_html(self, sid: str, turn_id: object) -> str:
        all_entries = self.message_cache.get(sid, [])
        entries = [
            e
            for e in all_entries
            if str(e.get("turn_id") or "") == str(turn_id)
        ]
        if not entries:
            return ""
        last_user_entry = next(
            (
                e
                for e in reversed(all_entries)
                if str(e.get("kind") or "chat") != "process"
                and str(e.get("role") or "") == "user"
            ),
            None,
        )
        return _render_turn(
            str(turn_id),
            entries,
            last_user_entry=last_user_entry,
        )

    def turn_process_html(self, sid: str, turn_id: object) -> str:
        """只重绘当前 turn 的过程区块，供前端增量 patch 保留用户折叠状态。"""
        entries = [
            e
            for e in self.message_cache.get(sid, [])
            if str(e.get("turn_id") or "") == str(turn_id)
        ]
        process_entries = [
            e for e in entries if str(e.get("kind") or "chat") == "process"
        ]
        raw_steps, _ = _collect_turn_raw_steps(entries, None)
        settled, started_at, ended_at = _turn_timing_bounds(entries, process_entries)
        return _render_turn_process(
            str(turn_id),
            raw_steps,
            live=not settled,
            started_at=started_at,
            ended_at=ended_at,
        )

    def append_user_message(
        self,
        sid: str,
        text: str,
        turn_id: object | None = None,
        *,
        attachments: list[dict[str, Any]] | None = None,
    ) -> str:
        # 功能：追加用户消息并标记所属 turn。
        entry = text_entry("user", text, now_text(), turn_id, attachments=attachments)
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

    def append_thinking_delta(
        self, sid: str, turn_id: object, chunk: str
    ) -> None:
        """增量更新当前回合的思考过程步骤。"""
        if not chunk:
            return
        entries = self.message_cache.setdefault(sid, [])
        proc = find_process_entry(entries, turn_id)
        if proc is not None and proc.get("steps"):
            last = proc["steps"][-1]
            if last.get("kind") == "thinking" and last.get("pending"):
                last["content"] = f"{last.get('content') or ''}{chunk}"
                proc["updated_at"] = now_epoch()
                return
        append_process_step(
            entries,
            turn_id,
            {"kind": "thinking", "content": chunk, "pending": True},
            open=False,
            settled=False,
        )

    def finalize_thinking(
        self, sid: str, turn_id: object, content: str
    ) -> None:
        """收口当前正在流式记录的思考步骤或追加完整思考步骤。"""
        clean = str(content or "").strip()
        if not clean:
            return
        entries = self.message_cache.setdefault(sid, [])
        proc = find_process_entry(entries, turn_id)
        if proc is not None and proc.get("steps"):
            last = proc["steps"][-1]
            if last.get("kind") == "thinking" and last.get("pending"):
                last["content"] = clean
                last["pending"] = False
                proc["updated_at"] = now_epoch()
                return
            if last.get("kind") == "thinking" and str(last.get("content") or "").strip() == clean:
                last["pending"] = False
                return
        append_process_step(
            entries,
            turn_id,
            {"kind": "thinking", "content": clean, "pending": False},
            open=False,
            settled=False,
        )

    def promote_streamed_narrative(
        self, sid: str, turn_id: object, content: str
    ) -> None:
        """把工具调用前产生的助手中间过渡文本从尾气泡收入过程时间线。"""
        entries = self.message_cache.setdefault(sid, [])
        if (
            entries
            and entries[-1].get("role") == "assistant"
            and str(entries[-1].get("phase") or "") != "final_answer"
            and str(entries[-1].get("turn_id") or "") == str(turn_id)
        ):
            entries.pop()
        self.streamed_sessions.discard(sid)
        clean = str(content or "").strip()
        if clean:
            append_process_step(
                entries,
                turn_id,
                {"kind": "narrative", "content": clean},
                open=False,
                settled=False,
            )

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

    # 在发送瞬间登记未结算过程条目，保证等待 API 首包期间也能立即展示计时时间线。
    def begin_process(self, sid: str, turn_id: object) -> None:
        entries = self.message_cache.setdefault(sid, [])
        if find_process_entry(entries, turn_id) is not None:
            return
        ts = now_epoch()
        entries.append(
            {
                "kind": "process",
                "turn_id": str(turn_id),
                "steps": [],
                "open": False,
                "settled": False,
                "started_at": ts,
                "updated_at": ts,
            }
        )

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
            open=False,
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
                entry["updated_at"] = now_epoch()
                return

    def settle_process(self, sid: str, turn_id: object) -> None:
        # 功能：结束指定 turn 内所有过程段。
        entries = self.message_cache.setdefault(sid, [])
        key = str(turn_id)
        found = False
        now = now_epoch()
        for entry in reversed(entries):
            if (
                entry.get("kind") == "process"
                and str(entry.get("turn_id") or "") == key
            ):
                for step in entry.get("steps") or []:
                    if isinstance(step, dict) and step.get("pending"):
                        step["pending"] = False
                entry["settled"] = True
                entry["open"] = False
                entry["settled_at"] = now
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
