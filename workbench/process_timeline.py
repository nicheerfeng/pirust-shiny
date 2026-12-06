"""回合过程时间线引擎：对标 Codev 风格的过程分组、差异统计、失败恢复与状态摘要（不含 Git 仓库变更统计）。"""

from __future__ import annotations

import difflib
import json
import re
from pathlib import Path
from typing import Any

EXPLORE_CATEGORIES = frozenset({"read", "search", "list"})

CATEGORY_LABELS: dict[str, str] = {
    "read": "读取",
    "search": "搜索",
    "list": "列表",
    "edit": "修改",
    "write": "写入",
    "command": "命令",
    "web": "网络",
    "subagent": "子代理",
    "other": "工具",
}

CATEGORY_PENDING_VERBS: dict[str, str] = {
    "read": "正在读取",
    "search": "正在搜索",
    "list": "正在列表",
    "edit": "正在修改",
    "write": "正在写入",
    "command": "正在执行",
    "web": "正在检索",
    "subagent": "正在委托",
    "other": "正在运行",
}

_THINK_PREFIX_RE = re.compile(
    r"^\s*<(think|thinking)>\s*([\s\S]*?)</\1>\s*", re.IGNORECASE
)
_THINK_OPEN_RE = re.compile(r"^\s*<(think|thinking)>\s*([\s\S]*)$", re.IGNORECASE)
_SHELL_WRAPPER_RE = re.compile(
    r"^(?:(?:powershell(?:\.exe)?|pwsh(?:\.exe)?)\s+(?:-[a-zA-Z-]+\s+)*-c(?:ommand)?\s+"
    r"|cmd(?:\.exe)?\s+/c\s+"
    r"|(?:/bin/)?(?:ba|z|da)?sh\s+-[lc]+\s+)",
    re.IGNORECASE,
)
_GREP_CMD_RE = re.compile(r"^\s*(?:git\s+grep|rg|ripgrep|grep|findstr)\b", re.IGNORECASE)
_NO_MATCH_RE = re.compile(
    r"(?:exit\s+(?:code|status)\s*[:=]?\s*1\b|no\s+match(?:es)?|0\s+matches|无匹配)",
    re.IGNORECASE,
)


def split_inline_thinking(
    text: str, existing_thinking: str = "", *, streaming: bool = False
) -> tuple[str, str]:
    """拆分句首 <think>...</think>，避免思考块混入最终答案或叙事文本。"""
    raw_text = str(text or "")
    extra = ""
    visible = raw_text

    matched = _THINK_PREFIX_RE.match(raw_text)
    if matched:
        extra = matched.group(2).strip()
        visible = raw_text[matched.end() :]
    elif streaming:
        opened = _THINK_OPEN_RE.match(raw_text)
        if opened:
            extra = opened.group(2).strip()
            visible = ""

    existing = str(existing_thinking or "").strip()
    if extra and existing and extra not in existing and existing not in extra:
        combined = f"{existing}\n\n{extra}"
    else:
        combined = extra or existing
    return visible.strip(), combined


def parse_args_dict(args: object) -> dict[str, Any]:
    """把工具参数尽可能规范成字典。"""
    if isinstance(args, dict):
        return args
    if isinstance(args, str):
        stripped = args.strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            try:
                loaded = json.loads(stripped)
                if isinstance(loaded, dict):
                    return loaded
            except ValueError:
                pass
    return {}


def normalize_tool_category(name: str) -> str:
    """将不同代理工具名归并到统一类别。"""
    key = str(name or "").strip().lower()
    if key in {
        "read",
        "read_file",
        "view_file",
        "cat",
        "open_file",
        "file_read",
        "read_many",
    }:
        return "read"
    if key in {
        "grep",
        "ripgrep",
        "rg",
        "find",
        "glob",
        "search",
        "search_files",
        "grep_search",
        "find_by_name",
        "code_search",
    }:
        return "search"
    if key in {"ls", "list", "list_dir", "list_directory", "dir", "tree"}:
        return "list"
    if key in {
        "edit",
        "edit_file",
        "replace_file_content",
        "multi_replace_file_content",
        "patch",
        "apply_patch",
        "str_replace",
        "str_replace_editor",
    }:
        return "edit"
    if key in {
        "write",
        "write_file",
        "create_file",
        "write_to_file",
        "save_file",
        "append_file",
    }:
        return "write"
    if key in {
        "bash",
        "sh",
        "shell",
        "exec",
        "run_command",
        "command",
        "terminal",
        "powershell",
        "pwsh",
    }:
        return "command"
    if key in {
        "web_search",
        "search_web",
        "fetch",
        "web_fetch",
        "curl",
        "http",
        "read_url",
    }:
        return "web"
    if key in {"task", "subagent", "invoke_subagent", "agent", "spawn_agent", "team"}:
        return "subagent"
    return "other"


def display_command(command: str) -> str:
    """去掉 powershell/cmd/bash 外壳包装并压缩空白，突出真实命令。"""
    text = str(command or "").strip()
    if not text:
        return ""
    stripped = _SHELL_WRAPPER_RE.sub("", text).strip()
    if len(stripped) >= 2 and stripped[0] == stripped[-1] and stripped[0] in {"'", '"'}:
        stripped = stripped[1:-1].strip()
    return " ".join(stripped.split())


def format_duration_zh(seconds: float | None) -> str:
    """按中文紧凑格式展示耗时，例如 1分9秒 / 12秒 / <1秒。"""
    if seconds is None:
        return ""
    try:
        total = max(0.0, float(seconds))
    except (TypeError, ValueError):
        return ""
    if total < 0.05:
        return ""
    if total < 1.0:
        return f"{total:.1f}秒"
    whole = int(round(total))
    if whole < 60:
        return f"{whole}秒"
    minutes, rem = divmod(whole, 60)
    if minutes < 60:
        return f"{minutes}分{rem}秒" if rem else f"{minutes}分"
    hours, rem_min = divmod(minutes, 60)
    return f"{hours}小时{rem_min}分" if rem_min else f"{hours}小时"


def compact_path_label(path_str: str) -> str:
    """把长路径压缩为可读短名（如 ui.py 或父目录/index.ts）。"""
    clean = str(path_str or "").strip().replace("\\", "/")
    if not clean:
        return ""
    parts = [p for p in clean.split("/") if p and p != "."]
    if not parts:
        return clean
    name = parts[-1]
    if len(parts) >= 2 and name in {"index.ts", "index.js", "index.py", "__init__.py"}:
        return f"{parts[-2]}/{name}"
    return name


def _extract_path_value(args: dict[str, Any]) -> str:
    for key in ("path", "file_path", "filePath", "target_file", "TargetFile", "file", "dir"):
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    paths = args.get("paths")
    if isinstance(paths, list) and paths and isinstance(paths[0], str):
        return paths[0].strip()
    return ""


def _extract_line_range(args: dict[str, Any]) -> str:
    start = args.get("StartLine") or args.get("start_line") or args.get("offset")
    end = args.get("EndLine") or args.get("end_line")
    limit = args.get("limit")
    try:
        start_num = int(start) if start is not None else None
    except (TypeError, ValueError):
        start_num = None
    try:
        end_num = int(end) if end is not None else None
    except (TypeError, ValueError):
        end_num = None
    try:
        limit_num = int(limit) if limit is not None else None
    except (TypeError, ValueError):
        limit_num = None

    if start_num is not None and end_num is not None and end_num >= start_num:
        return f"#L{start_num}-{end_num}"
    if start_num is not None and limit_num is not None and limit_num > 0:
        return f"#L{start_num}-{start_num + limit_num - 1}"
    if limit_num is not None and limit_num > 0:
        return f"#L1-{limit_num}"
    if start_num is not None and start_num > 0:
        return f"#L{start_num}"
    return ""


def _count_old_new_lines(old_text: str, new_text: str) -> tuple[int, int]:
    old_lines = old_text.splitlines() if old_text else []
    new_lines = new_text.splitlines() if new_text else []
    added = 0
    removed = 0
    matcher = difflib.SequenceMatcher(None, old_lines, new_lines)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "replace":
            removed += i2 - i1
            added += j2 - j1
        elif tag == "delete":
            removed += i2 - i1
        elif tag == "insert":
            added += j2 - j1
    return added, removed


def parse_diff_counts(
    args: dict[str, Any], unified: str = ""
) -> tuple[int, int] | None:
    """计算修改/写入的 (+added -removed) 行数统计。"""
    pairs: list[tuple[str, str]] = []
    for old_k, new_k in (
        ("oldText", "newText"),
        ("old_text", "new_text"),
        ("old_str", "new_str"),
        ("old_string", "new_string"),
        ("Target", "Replacement"),
        ("TargetContent", "ReplacementContent"),
    ):
        if old_k in args or new_k in args:
            pairs.append((str(args.get(old_k) or ""), str(args.get(new_k) or "")))

    edits = args.get("edits")
    if isinstance(edits, list):
        for edit in edits:
            if not isinstance(edit, dict):
                continue
            for old_k, new_k in (
                ("oldText", "newText"),
                ("old_text", "new_text"),
                ("Target", "Replacement"),
                ("old_str", "new_str"),
            ):
                if old_k in edit or new_k in edit:
                    pairs.append(
                        (str(edit.get(old_k) or ""), str(edit.get(new_k) or ""))
                    )
                    break

    if pairs:
        total_add = 0
        total_del = 0
        for old_t, new_t in pairs:
            add_n, del_n = _count_old_new_lines(old_t, new_t)
            total_add += add_n
            total_del += del_n
        return total_add, total_del

    patch_text = str(unified or args.get("patch") or args.get("diff") or "")
    if patch_text.strip():
        add_n = 0
        del_n = 0
        for line in patch_text.splitlines():
            if line.startswith("+++") or line.startswith("---"):
                continue
            if line.startswith("+"):
                add_n += 1
            elif line.startswith("-"):
                del_n += 1
        if add_n or del_n:
            return add_n, del_n

    content = args.get("content") or args.get("CodeContent")
    if isinstance(content, str) and content:
        return len(content.splitlines()), 0
    return None


def _build_diff_preview(path_label: str, args: dict[str, Any], unified: str) -> str:
    if str(unified or "").strip():
        return str(unified).strip()
    old_text = ""
    new_text = ""
    for old_k, new_k in (
        ("oldText", "newText"),
        ("old_text", "new_text"),
        ("old_str", "new_str"),
        ("Target", "Replacement"),
        ("TargetContent", "ReplacementContent"),
    ):
        if old_k in args or new_k in args:
            old_text = str(args.get(old_k) or "")
            new_text = str(args.get(new_k) or "")
            break
    if not (old_text or new_text):
        edits = args.get("edits")
        if isinstance(edits, list) and edits and isinstance(edits[0], dict):
            first = edits[0]
            old_text = str(first.get("oldText") or first.get("Target") or "")
            new_text = str(first.get("newText") or first.get("Replacement") or "")
    if not (old_text or new_text):
        return ""
    lines = list(
        difflib.unified_diff(
            old_text.splitlines(),
            new_text.splitlines(),
            fromfile=f"a/{path_label or 'file'}",
            tofile=f"b/{path_label or 'file'}",
            lineterm="",
            n=2,
        )
    )
    return "\n".join(lines)


def _truncate(text: str, limit: int = 88) -> str:
    flat = " ".join(str(text or "").split())
    if len(flat) <= limit:
        return flat
    return f"{flat[: max(1, limit - 1)].rstrip()}…"


def is_grep_no_match(
    category: str, args: dict[str, Any], result: str, is_error: bool
) -> bool:
    """区分 grep/rg 未命中（退出码 1）与真正的命令执行失败。"""
    if not is_error:
        return False
    res_clean = str(result or "").strip()
    if category == "search":
        return not res_clean or bool(_NO_MATCH_RE.search(res_clean))
    if category == "command":
        cmd = display_command(str(args.get("command") or args.get("CommandLine") or ""))
        if _GREP_CMD_RE.match(cmd):
            return not res_clean or bool(_NO_MATCH_RE.search(res_clean))
    return False


def describe_tool_step(step: dict[str, Any]) -> dict[str, Any]:
    """把单条工具过程步骤转换成 Codev 风格的结构化展示数据。"""
    detail = step.get("detail") if isinstance(step.get("detail"), dict) else {}
    name = str(step.get("name") or detail.get("name") or "工具").strip() or "工具"
    category = normalize_tool_category(name)
    verb = name if category == "other" else CATEGORY_LABELS[category]

    args_raw = detail.get("args")
    args = parse_args_dict(args_raw)
    result_text = str(detail.get("result") or "")
    raw_status = str(detail.get("status") or "done").lower()
    if raw_status == "error" and is_grep_no_match(category, args, result_text, True):
        status = "no_match"
    elif raw_status in {"pending", "error", "done"}:
        status = raw_status
    else:
        status = "done"

    status_label = {
        "pending": "执行中",
        "done": "已完成",
        "error": "执行失败",
        "no_match": "无匹配",
    }[status]

    path_val = _extract_path_value(args)
    short_path = compact_path_label(path_val)
    unified = str(detail.get("diff") or "")
    diff_counts = parse_diff_counts(args, unified)
    diff_preview = _build_diff_preview(short_path or path_val, args, unified)

    target = ""
    meta = ""
    file_path = ""

    if category == "read":
        target = short_path or _truncate(path_val, 72)
        meta = _extract_line_range(args)
        file_path = path_val
    elif category in {"edit", "write"}:
        target = short_path or _truncate(path_val, 72)
        if diff_counts is not None:
            meta = f"(+{diff_counts[0]} -{diff_counts[1]})"
        file_path = path_val
    elif category == "search":
        pattern = str(
            args.get("pattern") or args.get("query") or args.get("Pattern") or ""
        ).strip()
        if pattern and short_path:
            target = _truncate(f"{pattern} · {short_path}", 84)
        else:
            target = _truncate(pattern or short_path or path_val, 84)
        file_path = path_val
    elif category == "list":
        target = short_path or path_val or "."
        file_path = path_val
    elif category == "command":
        cmd = str(
            args.get("command") or args.get("CommandLine") or args.get("cmd") or ""
        )
        target = _truncate(display_command(cmd), 92)
    elif category == "web":
        target = _truncate(
            str(args.get("query") or args.get("url") or args.get("Url") or ""), 84
        )
    elif category == "subagent":
        target = _truncate(
            str(
                args.get("Role")
                or args.get("role")
                or args.get("description")
                or args.get("TypeName")
                or ""
            ),
            84,
        )

    if not target:
        fallback = str(detail.get("summary") or "").strip()
        if fallback:
            target = _truncate(fallback, 84)
        elif args:
            for val in args.values():
                if isinstance(val, str) and val.strip():
                    target = _truncate(val.strip(), 84)
                    break

    if isinstance(args_raw, str):
        args_text = args_raw.strip()
    elif args:
        args_text = json.dumps(args, ensure_ascii=False, indent=2)
    else:
        args_text = ""

    elapsed = detail.get("elapsed")
    elapsed_num: float | None = None
    if isinstance(elapsed, (int, float)):
        elapsed_num = float(elapsed)

    return {
        "kind": "tool",
        "id": str(detail.get("id") or step.get("id") or ""),
        "name": name,
        "category": category,
        "verb": verb,
        "status": status,
        "status_label": status_label,
        "target": target,
        "meta": meta,
        "file_path": file_path,
        "full_title": path_val or target,
        "diff_text": diff_preview,
        "args_text": args_text,
        "result_text": result_text,
        "elapsed": elapsed_num,
        "recovered": False,
    }


def _explore_summary(children: list[dict[str, Any]]) -> str:
    tokens: list[str] = []
    for child in children:
        label = child.get("target") or child.get("verb") or ""
        meta = child.get("meta") or ""
        piece = f"{label} {meta}".strip() if meta else label
        if piece:
            tokens.append(piece)
    count = len(children)
    if not tokens:
        return f"{count} 项"
    head = "、".join(tokens[:2])
    if len(tokens) > 2:
        return f"{count} 项 · {head} 等"
    return f"{count} 项 · {head}"


def build_turn_timeline(
    raw_steps: list[dict[str, Any]],
    *,
    live: bool = False,
    started_at: float | None = None,
    ended_at: float | None = None,
) -> dict[str, Any]:
    """把同一回合的原始过程步骤编译为紧凑单层时间线与实时摘要数据。"""
    normalized: list[dict[str, Any]] = []
    failed_cats: set[str] = set()
    tool_count = 0
    step_count = 0

    for idx, step in enumerate(raw_steps):
        if not isinstance(step, dict):
            continue
        raw_kind = str(step.get("kind") or "progress").strip() or "progress"
        raw_content = str(step.get("content") or "")

        if raw_kind == "tool":
            tool_desc = describe_tool_step(step)
            cat = tool_desc["category"]
            if tool_desc["status"] == "error":
                failed_cats.add(cat)
            elif tool_desc["status"] == "done" and cat in failed_cats:
                tool_desc["recovered"] = True
                failed_cats.discard(cat)
            tool_desc["step_id"] = f"tool-{tool_desc['id'] or idx}"
            tool_count += 1
            step_count += 1
            normalized.append(tool_desc)
            continue

        content_clean = raw_content.strip()
        if not content_clean:
            continue

        if raw_kind == "thinking":
            step_count += 1
            normalized.append(
                {
                    "kind": "thinking",
                    "step_id": f"think-{idx}",
                    "content": content_clean,
                    "pending": bool(step.get("pending", False)),
                    "preview": _truncate(content_clean, 96),
                }
            )
            continue

        if raw_kind == "narrative":
            visible, thinking_extra = split_inline_thinking(
                content_clean, streaming=live
            )
            if thinking_extra:
                step_count += 1
                normalized.append(
                    {
                        "kind": "thinking",
                        "step_id": f"think-{idx}",
                        "content": thinking_extra,
                        "pending": bool(live and not visible),
                        "preview": _truncate(thinking_extra, 96),
                    }
                )
            if visible:
                step_count += 1
                normalized.append(
                    {
                        "kind": "narrative",
                        "step_id": f"narr-{idx}",
                        "content": visible,
                    }
                )
            continue

        # 其余事件（如重试/压缩/提示）作为简洁 notice
        step_count += 1
        normalized.append(
            {
                "kind": "notice",
                "step_id": f"notice-{idx}",
                "content": content_clean,
                "label": str(step.get("name") or "提示"),
            }
        )

    # 合并连续 2+ 个探索类工具调用（读取/搜索/列表）
    steps: list[dict[str, Any]] = []
    run: list[dict[str, Any]] = []

    def _flush_explore() -> None:
        nonlocal run
        if len(run) >= 2:
            pending = any(item["status"] == "pending" for item in run)
            recovered = any(item.get("recovered") for item in run)
            steps.append(
                {
                    "kind": "explore",
                    "step_id": f"explore-{run[0]['step_id']}",
                    "pending": pending,
                    "label": "正在探索" if pending else "已探索",
                    "summary": _explore_summary(run),
                    "recovered": recovered,
                    "children": list(run),
                }
            )
        else:
            steps.extend(run)
        run = []

    for item in normalized:
        if item["kind"] == "tool" and item["category"] in EXPLORE_CATEGORIES:
            run.append(item)
            continue
        if run:
            _flush_explore()
        steps.append(item)
    if run:
        _flush_explore()

    # 头部状态文案与耗时
    elapsed_sec: float | None = None
    if (
        isinstance(started_at, (int, float))
        and isinstance(ended_at, (int, float))
        and ended_at >= started_at
    ):
        elapsed_sec = float(ended_at - started_at)
    elapsed_text = format_duration_zh(elapsed_sec)

    active_verb = "正在处理"
    if live and steps:
        tail = steps[-1]
        if tail["kind"] == "thinking":
            active_verb = "正在思考"
        elif tail["kind"] == "explore":
            active_verb = "正在探索"
        elif tail["kind"] == "tool":
            active_verb = CATEGORY_PENDING_VERBS.get(tail["category"], "正在运行")
        elif tail["kind"] == "narrative":
            active_verb = "正在输出"

    if live:
        state_text = active_verb
        header_status = "live"
    elif failed_cats:
        state_text = "已执行（含失败）"
        header_status = "error"
    else:
        state_text = "已完成"
        header_status = "done"

    meta_parts: list[str] = [f"{step_count} 个步骤"]
    if tool_count > 0:
        meta_parts.append(f"{tool_count} 次工具调用")
    if elapsed_text:
        meta_parts.append(f"用时 {elapsed_text}")

    ticker_rows: list[dict[str, Any]] = []
    for item in steps[-8:]:
        kind = item["kind"]
        if kind == "thinking":
            ticker_rows.append(
                {
                    "kind": "thinking",
                    "status": "pending" if item.get("pending") else "done",
                    "label": "思考中" if item.get("pending") else "已思考",
                    "text": item["preview"],
                    "meta": "",
                }
            )
        elif kind == "explore":
            ticker_rows.append(
                {
                    "kind": "explore",
                    "status": "pending" if item.get("pending") else "done",
                    "label": item["label"],
                    "text": item["summary"],
                    "meta": "",
                }
            )
        elif kind == "tool":
            ticker_rows.append(
                {
                    "kind": "tool",
                    "status": item["status"],
                    "label": f"{item['status_label']} · {item['verb']}",
                    "text": item["target"],
                    "meta": item["meta"],
                }
            )
        elif kind == "narrative":
            ticker_rows.append(
                {
                    "kind": "narrative",
                    "status": "done",
                    "label": "说明",
                    "text": _truncate(item["content"], 88),
                    "meta": "",
                }
            )
        else:
            ticker_rows.append(
                {
                    "kind": "notice",
                    "status": "done",
                    "label": item.get("label") or "提示",
                    "text": _truncate(item["content"], 88),
                    "meta": "",
                }
            )

    return {
        "steps": steps,
        "ticker_rows": ticker_rows,
        "status": header_status,
        "state_text": state_text,
        "step_count": step_count,
        "tool_count": tool_count,
        "elapsed_seconds": elapsed_sec,
        "elapsed_text": elapsed_text,
        "meta_text": " · ".join(meta_parts),
    }
