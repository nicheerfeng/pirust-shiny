"""数据层：会话索引、pi-rust 原生存档、附件与用量。

会话有两份事实：
    sqlite 索引 runtime-data/threads.sqlite3   标题、工作目录、模型、归档
    原生 JSONL  runtime-data/sessions/<id>/    消息与分支，由 pi-rust 写入，本层只读与新分支发布
"""

from __future__ import annotations

import json
import os
import sqlite3
import stat
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from itertools import islice
from pathlib import Path
from typing import Any, BinaryIO
from uuid import UUID, uuid4

from .kernel import (
    ATTACHMENTS,
    DATA,
    MAX_FILE,
    MAX_FRAME,
    MAX_IMAGE,
    SESSIONS,
    send_to_recycle_bin,
)

PAGE = 35


def _int(value: object, default: int = 0) -> int:
    """存档里的数字可能是字符串或缺失，统一在这里兜底。"""
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return default


def _json_object(text: bytes | str) -> dict | None:
    try:
        value = json.loads(text)
    except (ValueError, UnicodeError):
        return None
    return value if isinstance(value, dict) else None


def _size_of(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


UPLOAD_NOTE = "\n\n本轮上传文件（按需读取）：\n"
ChainEntry = tuple[str, int, bool]

# ── 会话索引 ──────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Thread:
    id: str
    title: str
    cwd: str
    model: str
    thinking: str
    file: str | None
    archived: int
    updated: float

    def public(self) -> dict:
        result = asdict(self)
        result.pop("file")
        return result


@contextmanager
def database():
    connection = sqlite3.connect(DATA / "threads.sqlite3", timeout=10.0)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA busy_timeout=10000")
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def initialize() -> None:
    with database() as connection:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA synchronous=NORMAL")
        connection.execute("""CREATE TABLE IF NOT EXISTS threads (
            id TEXT PRIMARY KEY, title TEXT NOT NULL, cwd TEXT NOT NULL,
            model TEXT NOT NULL, thinking TEXT NOT NULL, file TEXT,
            archived INTEGER NOT NULL, updated REAL NOT NULL)""")


def create(cwd: Path, model: str, thinking: str) -> Thread:
    thread = Thread(
        str(uuid4()), "新会话", str(cwd), model, thinking, None, 0, time.time()
    )
    with database() as connection:
        insert_thread(connection, thread)
    return thread


def insert_thread(connection: sqlite3.Connection, thread: Thread) -> None:
    # nosemgrep: python-sql-injection
    connection.execute(
        "INSERT INTO threads VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        tuple(asdict(thread).values()),
    )


# 正文搜索可在读取索引时排除归档，避免归档会话占用搜索上限。
def threads(*, include_archived: bool = True) -> list[Thread]:
    with database() as connection:
        return [
            Thread(**row)
            # nosemgrep: python-sql-injection
            for row in connection.execute(
                "SELECT * FROM threads WHERE (? OR archived = 0) ORDER BY updated DESC LIMIT 500",
                (include_archived,),
            )
        ]


def get(identity: str) -> Thread:
    with database() as connection:
        # nosemgrep: python-sql-injection
        row = connection.execute(
            "SELECT * FROM threads WHERE id = ?", (identity,)
        ).fetchone()
    if row is None:
        raise ValueError("会话不存在")
    return Thread(**row)


_UPDATABLE = {"title", "model", "thinking", "file", "archived"}


def update(identity: str, **fields) -> Thread:
    """只允许修改白名单字段；整行回写，不拼接列名。"""
    if not fields.keys() <= _UPDATABLE:
        raise ValueError("无效的会话属性")
    current = get(identity)
    merged = replace(current, updated=time.time(), **fields)
    with database() as connection:
        # nosemgrep: python-sql-injection
        connection.execute(
            "UPDATE threads SET"
            " title = ?, cwd = ?, model = ?, thinking = ?,"
            " file = ?, archived = ?, updated = ?"
            " WHERE id = ?",
            (
                merged.title,
                merged.cwd,
                merged.model,
                merged.thinking,
                merged.file,
                merged.archived,
                merged.updated,
                identity,
            ),
        )
    return merged


# ── 原生存档 ──────────────────────────────────────────────────────────────────


def directory(thread: Thread) -> Path:
    if str(UUID(thread.id)) != thread.id:
        raise ValueError("无效的会话标识")
    path = SESSIONS / thread.id
    if path.resolve() != path:
        raise ValueError("会话目录越界")
    return path


def checked_file(thread: Thread, path: Path) -> Path:
    if (
        path.suffix != ".jsonl"
        or path.parent != directory(thread)
        or path.resolve() != path
    ):
        raise ValueError("Pi Rust 存档路径越界")
    if not path.is_file():
        raise FileNotFoundError("原生会话文件缺失")
    metadata = path.stat(follow_symlinks=False)
    if getattr(metadata, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("Pi Rust 存档不能是链接")
    with path.open("rb") as handle:
        header = _json_object(handle.readline(65536))
    if (
        header is None
        or header.get("type") != "session"
        or header.get("id") != thread.id
    ):
        raise ValueError("原生会话标识不匹配")
    if Path(header.get("cwd") or "").resolve() != Path(thread.cwd).resolve():
        raise ValueError("原生会话的工作目录不匹配")
    return path


def file_for(thread: Thread) -> Path | None:
    root = directory(thread)
    if thread.file:
        path = root / thread.file
        return checked_file(thread, path)
    matches = list(root.glob(f"*_{thread.id}.jsonl"))
    if len(matches) > 1:
        raise ValueError("找到多份原生存档，无法确定恢复来源")
    return checked_file(thread, matches[0]) if matches else None


def file_for_safe(thread: Thread) -> Path | None:
    """file_for 的不抛异常版本。"""
    try:
        return file_for(thread)
    except (ValueError, OSError):
        return None


def entries_of(path: Path) -> list[dict]:
    out: list[dict] = []
    with path.open("rb") as handle:
        while line := handle.readline(MAX_FRAME + 1):
            if len(line) > MAX_FRAME:
                break
            try:
                entry = json.loads(line)
            except (ValueError, UnicodeError):
                continue
            if isinstance(entry, dict) and entry.get("type") != "session":
                out.append(entry)
    return out


def message_blocks(message: dict) -> tuple[str, str, list]:
    content = message.get("content")
    if isinstance(content, str):
        return content[:120000], "", []
    if not isinstance(content, list):
        return "", "", []
    text, thinking, tools = [], [], []
    for block in content:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text":
            text.append(str(block.get("text", ""))[:120000])
        elif block.get("type") == "thinking":
            thinking.append(str(block.get("thinking", ""))[:24000])
        elif block.get("type") == "toolCall":
            tools.append(block)
    return "\n".join(text)[:120000], "\n".join(thinking)[:24000], tools


def compact_result(value: object, size: int = 12000) -> str:
    if isinstance(value, dict) and "content" in value:
        return message_blocks(value)[0][:size]
    if value is None:
        return ""
    return (value if isinstance(value, str) else json.dumps(value, ensure_ascii=False))[
        :size
    ]


def render_entry(entry: dict) -> list[dict]:
    message = entry.get("message") or {}
    if not isinstance(message, dict):
        return []
    key = str(entry.get("id") or "")
    if entry.get("type") == "compaction":
        return [{"id": key, "kind": "notice", "text": "已压缩上下文"}]
    text, thinking, tools = message_blocks(message)
    role = message.get("role")
    if role == "toolResult":
        return [
            {
                "id": f"tool-{message.get('toolCallId', key)}",
                "kind": "tool",
                "title": message.get("toolName", "工具"),
                "output": text[:12000],
                "status": "error" if message.get("isError") else "done",
            }
        ]
    if role not in {"user", "assistant"}:
        return []
    if role == "user" and isinstance(message.get("content"), list):
        count = sum(
            isinstance(block, dict) and block.get("type") == "image"
            for block in message["content"]
        )
        if count:
            text += f"\n\n附有 {count} 张图片"
    cards = []
    if text or thinking or message.get("errorMessage"):
        card = {
            "id": key,
            "kind": role,
            "text": text,
            "thinking": thinking,
            "error": str(message.get("errorMessage") or "")[:2000],
        }
        if role == "user":
            card["forkEntry"] = key
        cards.append(card)
    for tool in tools:
        cards.append(
            {
                "id": f"tool-{tool.get('id', key)}",
                "kind": "tool",
                "title": tool.get("name", "工具"),
                "arguments": compact_result(tool.get("arguments"), 5000),
            }
        )
    return cards


def message_items(message: dict) -> list[dict]:
    """把存档消息转成界面用的消息条目。"""
    role = str(message.get("role") or "")
    if role not in {"user", "assistant"}:
        return []
    text, _, _ = message_blocks(message)
    ref_files: list[dict[str, str]] = []
    if role == "user" and text:
        text, ref_files = _split_upload_refs(text)
    images: list[dict] = []
    content = message.get("content")
    if isinstance(content, list):
        img_idx = 0
        for block in content:
            if isinstance(block, dict) and block.get("type") == "image":
                img_idx += 1
                b64 = str(block.get("data") or "").strip()
                mime = str(block.get("mimeType") or "image/png").strip() or "image/png"
                url = f"data:{mime};base64,{b64}" if b64 else ""
                images.append(
                    {
                        "name": f"图片 {img_idx}",
                        "kind": "image",
                        "url": url,
                        "path": "",
                    }
                )
    attachments = [*images, *ref_files]
    if not text.strip() and not attachments:
        return []
    item: dict[str, Any] = {
        "role": role,
        "text": text,
        "status": "done",
    }
    if attachments:
        item["attachments"] = attachments
    return [item]


def usage_of(path: Path) -> dict[str, Any] | None:
    """读取当前分支的用量：最后一轮 + 累计。"""
    last: dict[str, Any] | None = None
    used = 0
    inp = out = cache_read = cache_write = 0
    compactions = 0
    cost = 0.0
    has_cost = False
    for entry in active_entries(path):
        if entry.get("type") == "compaction":
            compactions += 1
            continue
        message = entry.get("message")
        if not isinstance(message, dict) or message.get("role") != "assistant":
            continue
        usage = message.get("usage")
        if not isinstance(usage, dict):
            continue
        amounts = usage.get("cost")
        if isinstance(amounts, dict) and isinstance(amounts.get("total"), (float, int)):
            cost += amounts["total"]
            has_cost = True
        inp += _int(usage.get("input"))
        out += _int(usage.get("output"))
        cache_read += _int(usage.get("cacheRead"))
        cache_write += _int(usage.get("cacheWrite"))
        turn_input = _int(usage.get("input"))
        turn_output = _int(usage.get("output"))
        turn_cache = _int(usage.get("cacheRead")) + _int(usage.get("cacheWrite"))
        last = {
            "input": turn_input,
            "output": turn_output,
            "totalTokens": _int(usage.get("totalTokens")) or turn_input + turn_output,
        }
        if turn_input + turn_output + turn_cache:
            used = turn_input + turn_cache + turn_output
    if last is None:
        return None
    return {
        "used": used,
        "compactions": compactions,
        "cost": cost if has_cost else None,
        "last": last,
        "total": {
            "input": inp,
            "output": out,
            "cacheRead": cache_read,
            "cacheWrite": cache_write,
            "totalTokens": inp + out,
        },
    }


def branch_index(
    handle: BinaryIO, *, strict: bool = False
) -> dict[str, tuple[str | None, int, bool]]:
    records: dict[str, tuple[str | None, int, bool]] = {}
    while True:
        offset = handle.tell()
        line = handle.readline(MAX_FRAME + 1)
        if not line:
            break
        if len(line) > MAX_FRAME:
            raise ValueError("存档包含超出读取上限的记录")
        try:
            entry = json.loads(line)
        except (ValueError, UnicodeError):
            if strict:
                raise ValueError("原生存档包含损坏的记录") from None
            continue
        if not isinstance(entry, dict):
            if strict:
                raise ValueError("原生存档包含无效的记录")
            continue
        if entry.get("type") == "session":
            if strict:
                raise ValueError("原生存档包含重复的会话头")
            continue
        identity = entry.get("id")
        parent = entry.get("parentId")
        if not isinstance(identity, str) or (
            parent is not None and not isinstance(parent, str)
        ):
            if strict:
                raise ValueError("原生存档的记录标识无效")
            continue
        if strict and identity in records:
            raise ValueError("原生存档包含重复的记录标识")
        records[identity] = (
            parent,
            offset,
            entry.get("type") in {"message", "compaction"},
        )
        if len(records) > 200000:
            raise ValueError("会话记录数量超过历史读取上限")
    return records


def active_chain(
    handle: BinaryIO, *, strict: bool = False, entry_id: str | None = None
) -> Iterator[ChainEntry]:
    records = branch_index(handle, strict=strict)
    leaf = entry_id or next(reversed(records), None)
    visited = set()
    while leaf in records and leaf not in visited:
        visited.add(leaf)
        identity = leaf
        leaf, offset, visible = records[identity]
        yield identity, offset, visible
    if strict and leaf is not None:
        raise ValueError("原生存档的当前分支不完整")


def history(thread: Thread, before: int | None = None) -> tuple[list[dict], int | None]:
    path = file_for(thread)
    if path is None:
        return [], None
    with path.open("rb") as handle:
        active = []
        for _, offset, visible in active_chain(handle):
            if visible and (before is None or offset < before):
                active.append(offset)
                if len(active) > PAGE:
                    break
        projection: dict[str, dict] = {}
        for offset in reversed(active[:PAGE]):
            handle.seek(offset)
            record = _json_object(handle.readline(MAX_FRAME + 1))
            if record is None:
                continue
            for card in render_entry(record):
                projection.setdefault(card["id"], {}).update(card)
    return list(projection.values()), active[PAGE - 1] if len(active) > PAGE else None


def find_appended_prompt(path: Path, start: int, prompt: str) -> str | None:
    matches = []
    with path.open("rb") as handle:
        handle.seek(start)
        while line := handle.readline(MAX_FRAME + 1):
            if len(line) > MAX_FRAME:
                break
            try:
                entry = json.loads(line)
            except (ValueError, UnicodeError):
                continue
            message = entry.get("message") if isinstance(entry, dict) else None
            if not isinstance(message, dict) or message.get("role") != "user":
                continue
            content = message.get("content")
            if isinstance(content, list):
                content = "\n".join(
                    block.get("text", "")
                    for block in content
                    if isinstance(block, dict) and block.get("type") == "text"
                )
            identity = entry.get("id")
            if content == prompt and isinstance(identity, str):
                matches.append(identity)
                if len(matches) > 1:
                    return None
    return matches[0] if matches else None


def branch_nodes(thread: Thread) -> list[dict]:
    path = file_for(thread)
    if path is None:
        return []
    with path.open("rb") as stream:
        records = branch_index(stream)
        parents = {parent for parent, _, _ in records.values() if parent}
        nodes = []
        for key in list(records)[-160:]:
            parent, offset, visible = records[key]
            leaf = key not in parents
            if not visible and not leaf:
                continue
            stream.seek(offset)
            entry = _json_object(stream.readline(MAX_FRAME + 1)) or {}
            message = entry.get("message") or {}
            text, _, _ = message_blocks(message)
            nodes.append(
                {
                    "id": key,
                    "parent": parent,
                    "leaf": leaf,
                    "role": message.get("role"),
                    "text": " ".join(text.split())[:100] or str(entry.get("type", "")),
                }
            )
        return nodes


def fork(
    thread: Thread, entry_id: str | None = None, *, through: bool = False
) -> tuple[Thread, str | None]:
    source = file_for(thread)
    if source is None:
        raise ValueError("会话尚无原生存档，请在首轮完成后分叉")
    with source.open("rb") as original:
        if os.fstat(original.fileno()).st_size > 128 * 1024 * 1024:
            raise ValueError("原生存档超过 128 MiB，无法分叉")
        header = _json_object(original.readline(65536))
        if header is None:
            raise ValueError("原生存档缺少会话头")
        chain = list(
            active_chain(original, strict=True, entry_id=entry_id if through else None)
        )
        chain.reverse()
        if not chain:
            raise ValueError("会话尚无可分叉的历史")
        draft = None
        if entry_id is not None and not through:
            chain, draft = before_prompt(original, chain, entry_id)
        return publish_fork(thread, source, original, header, chain), draft


def before_prompt(
    handle: BinaryIO, chain: list[ChainEntry], entry_id: str
) -> tuple[list[ChainEntry], str]:
    for position, (identity, offset, _) in enumerate(chain):
        if identity != entry_id:
            continue
        handle.seek(offset)
        entry = _json_object(handle.readline(MAX_FRAME + 1))
        message = (entry or {}).get("message")
        if (
            entry is not None
            and entry.get("type") == "message"
            and isinstance(message, dict)
            and message.get("role") == "user"
        ):
            text, _, _ = message_blocks(message)
            draft, separator, references = text.rpartition(UPLOAD_NOTE)
            if separator and all(
                is_attachment_reference(line) for line in references.split("\n")
            ):
                text = draft
            return chain[:position], text[:100000]
        break
    raise ValueError("这条用户消息已不在当前分支，请重新打开会话后再试")


def _extract_attachment_ref(line: str) -> tuple[str, str] | None:
    clean = str(line or "").strip()
    if not clean.startswith("- "):
        return None
    body = clean[2:].strip()
    label, separator, filename = body.rpartition(" → ")
    raw_path = filename.strip() if separator else body
    if not raw_path:
        return None
    try:
        target = Path(raw_path)
        if not target.is_relative_to(ATTACHMENTS):
            return None
    except (ValueError, OSError):
        return None
    return (label.strip() or target.name or raw_path, raw_path)


def is_attachment_reference(line: str) -> bool:
    return _extract_attachment_ref(line) is not None


def _split_upload_refs(text: str) -> tuple[str, list[dict[str, str]]]:
    draft, separator, references = str(text or "").rpartition(UPLOAD_NOTE)
    if not separator:
        return text, []
    lines = [line for line in references.split("\n") if line.strip()]
    parsed = [_extract_attachment_ref(line) for line in lines]
    if not parsed or any(item is None for item in parsed):
        return text, []
    files: list[dict[str, str]] = []
    for name, raw_path in parsed:
        if not name and not raw_path:
            continue
        suffix = Path(raw_path).suffix.lower()
        files.append(
            {
                "name": name,
                "path": raw_path,
                "kind": "image" if suffix in IMAGE_TYPES else "file",
            }
        )
    return draft.rstrip(), files


def publish_fork(
    thread: Thread,
    source: Path,
    original: BinaryIO,
    header: dict,
    chain: list[ChainEntry],
) -> Thread:
    identity = str(uuid4())
    now = datetime.now(timezone.utc)
    filename = f"{now.strftime('%Y-%m-%dT%H-%M-%S')}_{identity}.jsonl"
    branch = Thread(
        identity,
        f"{thread.title[:94]}（分叉）",
        thread.cwd,
        thread.model,
        thread.thinking,
        filename,
        0,
        now.timestamp(),
    )
    target = directory(branch)
    target.mkdir()
    temporary = target / ".pending"
    destination = target / filename
    header.update(
        id=identity,
        timestamp=now.isoformat().replace("+00:00", "Z"),
        parentSession=str(source),
    )
    with temporary.open("xb") as output:
        output.write((json.dumps(header, ensure_ascii=False) + "\n").encode("utf-8"))
        for _, offset, _ in chain:
            original.seek(offset)
            output.write(original.readline(MAX_FRAME + 1).rstrip(b"\r\n") + b"\n")
        output.flush()
        os.fsync(output.fileno())
    with database() as connection:
        insert_thread(connection, branch)
        temporary.rename(destination)
        checked_file(branch, destination)
    return branch


def rollback_last_user_turn(thread: Thread, entry_id: str = "") -> dict[str, Any]:
    """回撤当前分支最后一条用户消息及其之后的所有回合，并返回供输入框恢复的文本与附件。"""
    source = file_for(thread)
    if source is None:
        raise ValueError("会话尚无原生存档，无法回撤")
    with source.open("rb") as original:
        if os.fstat(original.fileno()).st_size > 128 * 1024 * 1024:
            raise ValueError("原生存档超过 128 MiB，无法回撤")
        header_line = original.readline(65536)
        header = _json_object(header_line)
        if header is None:
            raise ValueError("原生存档缺少会话头")
        chain = list(active_chain(original, strict=True))
        chain.reverse()
        if not chain:
            raise ValueError("当前分支没有可回撤的消息")

        user_idx = -1
        user_entry: dict | None = None
        for idx in range(len(chain) - 1, -1, -1):
            ident, offset, visible = chain[idx]
            if not visible:
                continue
            original.seek(offset)
            entry = _json_object(original.readline(MAX_FRAME + 1))
            message = (entry or {}).get("message")
            if (
                entry is not None
                and entry.get("type") == "message"
                and isinstance(message, dict)
                and message.get("role") == "user"
            ):
                user_idx = idx
                user_entry = entry
                break

        if user_idx < 0 or user_entry is None:
            raise ValueError("没有找到可回撤的用户消息")
        target_id = str(user_entry.get("id") or "")
        if entry_id and target_id and entry_id != target_id:
            raise ValueError("仅支持回撤当前分支的最后一条用户消息")

        message = user_entry["message"]
        raw_text, _, _ = message_blocks(message)
        draft_text, ref_files = _split_upload_refs(raw_text)

        images: list[dict[str, str]] = []
        content = message.get("content")
        if isinstance(content, list):
            img_idx = 0
            for block in content:
                if isinstance(block, dict) and block.get("type") == "image":
                    img_idx += 1
                    b64 = str(block.get("data") or "").strip()
                    mime = str(block.get("mimeType") or "image/png").strip() or "image/png"
                    if b64:
                        images.append(
                            {"name": f"图片 {img_idx}", "mime": mime, "data": b64}
                        )

        kept_lines: list[bytes] = [header_line.rstrip(b"\r\n") + b"\n"]
        for _, offset, _ in chain[:user_idx]:
            original.seek(offset)
            kept_lines.append(original.readline(MAX_FRAME + 1).rstrip(b"\r\n") + b"\n")

    temporary = source.with_name(f".{source.name}.{uuid4().hex}.rollback.tmp")
    with temporary.open("xb") as output:
        output.writelines(kept_lines)
        output.flush()
        os.fsync(output.fileno())
    os.replace(temporary, source)
    update(thread.id)

    return {
        "entry_id": target_id,
        "text": draft_text,
        "files": ref_files,
        "images": images,
        "remaining_entries": user_idx,
    }


def sync_entry_ids(thread: Thread, cache_entries: list[dict[str, Any]]) -> bool:
    """用磁盘 JSONL 尾部的真实 entry_id 补齐内存缓存中缺失 ID 的实时消息。"""
    if not cache_entries:
        return False
    path = file_for_safe(thread)
    if path is None:
        return False
    disk_users: list[str] = []
    disk_assistants: list[str] = []
    for entry in active_entries(path):
        ident = str(entry.get("id") or "")
        msg = entry.get("message")
        if not ident or not isinstance(msg, dict):
            continue
        role = str(msg.get("role") or "")
        if role == "user":
            disk_users.append(ident)
        elif role == "assistant":
            _, _, tools = message_blocks(msg)
            if not tools:
                disk_assistants.append(ident)

    changed = False
    u_i = 0
    a_i = 0
    for item in cache_entries:
        if item.get("kind") != "chat":
            continue
        role = item.get("role")
        if role == "user":
            if u_i < len(disk_users):
                if not item.get("entry_id"):
                    item["entry_id"] = disk_users[u_i]
                    changed = True
                u_i += 1
        elif role == "assistant" and item.get("phase") == "final_answer":
            if a_i < len(disk_assistants):
                if not item.get("entry_id"):
                    item["entry_id"] = disk_assistants[a_i]
                    changed = True
                a_i += 1
    return changed


# ── 附件 ──────────────────────────────────────────────────────────────────────

IMAGE_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}

FILE_TYPES = {
    ".txt",
    ".md",
    ".csv",
    ".tsv",
    ".json",
    ".jsonl",
    ".xml",
    ".yaml",
    ".yml",
    ".toml",
    ".pdf",
    ".xlsx",
    ".docx",
    ".py",
    ".r",
    ".sql",
    ".log",
}


def image_matches(path: Path, kind: str) -> bool:
    """按文件头判断图片内容与扩展名是否一致。"""
    with path.open("rb") as handle:
        header = handle.read(16)
    if kind == "image/png":
        return header.startswith(b"\x89PNG\r\n\x1a\n")
    if kind == "image/jpeg":
        return header.startswith(b"\xff\xd8\xff")
    if kind == "image/gif":
        return header.startswith((b"GIF87a", b"GIF89a"))
    return header[:4] == b"RIFF" and header[8:12] == b"WEBP"


def validate_attachment(path: Path, suffix: str) -> bool:
    """返回是否是图片；不合法时抛 ValueError。"""
    image_kind = IMAGE_TYPES.get(suffix)
    if not image_kind and suffix not in FILE_TYPES:
        raise ValueError(f"不支持的附件格式 {suffix or '（无扩展名）'}")
    size = _size_of(path)
    limit = MAX_IMAGE if image_kind else MAX_FILE
    if size > limit:
        raise ValueError(f"附件超过 {limit // (1024 * 1024)} MiB 上限")
    if image_kind and not image_matches(path, image_kind):
        raise ValueError("图片内容与扩展名不符")
    return bool(image_kind)


_WIN_RESERVED_NAMES = frozenset(
    {
        "CON", "PRN", "AUX", "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)


# 清洗上传文件名，保留中文、字母、数字与常用标点，拦截路径穿越与非法字符。
def _safe_upload_parts(raw_name: str) -> tuple[str, str]:
    base = str(raw_name or "file").replace("\\", "/").split("/")[-1]
    parsed = Path(base)
    suffix = "".join(c for c in parsed.suffix.lower() if c.isalnum() or c == ".")[:20]
    stem = parsed.stem if suffix else base
    # 替换控制字符及 Windows/POSIX 危险字符，折叠多余空格与首尾点号。
    cleaned = "".join(
        "_" if (ord(c) < 32 or ord(c) == 127 or c in '<>:"/\\|?*') else c
        for c in stem
    )
    cleaned = " ".join(cleaned.replace("..", "_").split()).strip(" ._")
    if not cleaned:
        cleaned = "file"
    if cleaned.upper() in _WIN_RESERVED_NAMES:
        cleaned = f"_{cleaned}"
    return cleaned[:120], suffix


# 在目录内分配不冲突的可读文件名（同名依次递增 _1、_2...）。
def _unique_upload_dest(target_dir: Path, stem: str, suffix: str) -> Path:
    cand = target_dir / f"{stem}{suffix}"
    if not cand.exists():
        return cand
    for idx in range(1, 10000):
        cand = target_dir / f"{stem}_{idx}{suffix}"
        if not cand.exists():
            return cand
    return target_dir / f"{stem}_{uuid4().hex[:8]}{suffix}"


def store_uploads(thread_key: str, uploads: list[dict]) -> list[dict]:
    """把浏览器上传的临时文件落盘到该会话的附件目录（保留可读原名，同名自动递增 _1/_2）。"""
    safe_key = (
        "".join(c if c.isalnum() or c in "-_" else "_" for c in thread_key)[:80]
        or "thread"
    )
    target_dir = ATTACHMENTS / safe_key
    target_dir.mkdir(parents=True, exist_ok=True)
    out: list[dict] = []
    for upload in uploads:
        source = Path(upload["datapath"])
        name = Path(str(upload.get("name") or "file").replace("\\", "/")).name[:200]
        stem, suffix = _safe_upload_parts(name)
        is_image = validate_attachment(source, suffix)
        dest = _unique_upload_dest(target_dir, stem, suffix)
        dest.write_bytes(source.read_bytes())
        out.append(
            {"name": name, "path": str(dest), "kind": "image" if is_image else "file"}
        )
    return out


# ── 导出、删除与正文检索 ──────────────────────────────────────────────────────


def set_archived(thread_id: str, archived: bool) -> Thread:
    """归档只改索引标记：存档、附件、项目目录都不动。"""
    return update(thread_id, archived=1 if archived else 0)


def delete_thread(thread: Thread) -> None:
    """删除一个会话：目录进回收站，索引行移除。"""
    folder = directory(thread)
    if folder.is_dir():
        send_to_recycle_bin(folder)
    with database() as connection:
        # nosemgrep: python-sql-injection
        connection.execute("DELETE FROM threads WHERE id = ?", (thread.id,))


def active_entries(path: Path) -> Iterator[dict]:
    with path.open("rb") as stream:
        offsets = [offset for _, offset, visible in active_chain(stream) if visible]
        for offset in reversed(offsets):
            stream.seek(offset)
            entry = _json_object(stream.readline(MAX_FRAME + 1))
            if entry is not None:
                yield entry


# 直接从原生存档读取当前分支，不启动运行器。
def _entry_timestamp_str(entry: dict, message: dict | None = None) -> str:
    raw = entry.get("timestamp")
    if raw:
        return str(raw)
    if isinstance(message, dict) and message.get("timestamp") is not None:
        val = message.get("timestamp")
        try:
            num = float(val)
            if num > 1e12:
                num /= 1000.0
            return datetime.fromtimestamp(num, tz=timezone.utc).isoformat()
        except (TypeError, ValueError, OSError):
            return str(val)
    return ""


def _parse_iso_or_epoch(value: object) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        return num / 1000.0 if num > 1e12 else num
    text = str(value).strip()
    if not text:
        return None
    try:
        num = float(text)
        return num / 1000.0 if num > 1e12 else num
    except ValueError:
        pass
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def read_thread_messages(thread: Thread) -> list[dict]:
    path = file_for(thread)
    if path is None:
        return []
    items: list[dict[str, Any]] = []
    tool_index: dict[str, dict[str, Any]] = {}
    current_turn = "turn-0"
    turn_seq = 0
    for entry in active_entries(path):
        entry_id = str(entry.get("id") or "")
        entry_type = str(entry.get("type") or "")
        if entry_type == "compaction":
            ts_str = _entry_timestamp_str(entry)
            items.append(
                {
                    "type": "process_step",
                    "process_kind": "notice",
                    "content": "已压缩上下文",
                    "turn_id": current_turn,
                    "timestamp": ts_str,
                    "entry_id": entry_id,
                }
            )
            continue
        message = entry.get("message")
        if not isinstance(message, dict):
            continue
        ts_str = _entry_timestamp_str(entry, message)
        role = str(message.get("role") or "")
        if role == "user":
            turn_seq += 1
            current_turn = entry_id or f"turn-{turn_seq}"
            for item in message_items(message):
                items.append(
                    {
                        **item,
                        "entry_id": entry_id,
                        "turn_id": current_turn,
                        "timestamp": ts_str,
                    }
                )
            continue
        if role == "toolResult":
            res_text, _, _ = message_blocks(message)
            call_id = str(message.get("toolCallId") or "")
            is_err = bool(message.get("isError"))
            target = tool_index.get(call_id) if call_id else None
            if target is not None:
                detail = target["detail"]
                detail["result"] = res_text[:12000]
                detail["status"] = "error" if is_err else "done"
                start_sec = _parse_iso_or_epoch(target.get("timestamp"))
                end_sec = _parse_iso_or_epoch(ts_str)
                if start_sec is not None and end_sec is not None and end_sec >= start_sec:
                    detail["elapsed"] = round(end_sec - start_sec, 2)
                if ts_str:
                    detail["ended_timestamp"] = ts_str
            else:
                tool_name = str(message.get("toolName") or "工具")
                items.append(
                    {
                        "type": "process_step",
                        "process_kind": "tool",
                        "name": tool_name,
                        "content": f"{tool_name} {'执行失败' if is_err else '执行完成'}",
                        "turn_id": current_turn,
                        "timestamp": ts_str,
                        "entry_id": entry_id,
                        "detail": {
                            "id": call_id,
                            "result": res_text[:12000],
                            "status": "error" if is_err else "done",
                        },
                    }
                )
            continue
        if role != "assistant":
            continue
        text, thinking, tools = message_blocks(message)
        err = str(message.get("errorMessage") or "").strip()
        if thinking.strip():
            items.append(
                {
                    "type": "process_step",
                    "process_kind": "thinking",
                    "content": thinking.strip(),
                    "turn_id": current_turn,
                    "timestamp": ts_str,
                    "entry_id": entry_id,
                }
            )
        if tools:
            if text.strip():
                items.append(
                    {
                        "type": "process_step",
                        "process_kind": "narrative",
                        "content": text.strip(),
                        "turn_id": current_turn,
                        "timestamp": ts_str,
                        "entry_id": entry_id,
                    }
                )
            for idx, tool in enumerate(tools):
                if not isinstance(tool, dict):
                    continue
                tool_id = str(tool.get("id") or f"{entry_id}-tool-{idx}")
                tool_name = str(tool.get("name") or "工具")
                tool_item: dict[str, Any] = {
                    "type": "process_step",
                    "process_kind": "tool",
                    "name": tool_name,
                    "content": f"{tool_name} 开始执行",
                    "turn_id": current_turn,
                    "timestamp": ts_str,
                    "entry_id": entry_id,
                    "detail": {
                        "id": tool_id,
                        "args": tool.get("arguments"),
                        "result": "",
                        "status": "done",
                    },
                }
                if tool_id:
                    tool_index[tool_id] = tool_item
                items.append(tool_item)
        elif text.strip() or err:
            items.append(
                {
                    "role": "assistant",
                    "text": text if text.strip() else err,
                    "status": "error" if err and not text.strip() else "done",
                    "phase": "final_answer",
                    "turn_id": current_turn,
                    "timestamp": ts_str,
                    "entry_id": entry_id,
                }
            )
    return items


def reference_text(thread: Thread) -> str:
    path = file_for(thread)
    if path is None:
        return ""
    recent: list[str] = []
    with path.open("rb") as stream:
        offsets = [
            offset for _, offset, visible in islice(active_chain(stream), 40) if visible
        ]
        for offset in offsets:
            stream.seek(offset)
            entry = _json_object(stream.readline(MAX_FRAME + 1)) or {}
            message = entry.get("message") or {}
            if message.get("role") in {"user", "assistant"}:
                text, _, _ = message_blocks(message)
                if text.strip():
                    recent.append(f"{message['role']}: {text[:1600]}")
    return "\n\n".join(reversed(recent))[-8000:]


def export_json(thread: Thread) -> str:
    path = file_for(thread)
    messages = []
    if path is not None:
        for entry in active_entries(path):
            message = entry.get("message")
            if isinstance(message, dict):
                messages.extend(
                    {**item, "entry_id": entry.get("id")}
                    for item in message_items(message)
                )
    return (
        json.dumps(
            {"session": thread.public(), "messages": messages},
            ensure_ascii=False,
            indent=2,
        )
        + "\n"
    )


def export_markdown(thread: Thread) -> str:
    """把当前分支导出成 Markdown：只取正文与工具名。"""
    lines = [
        f"# {thread.title}",
        "",
        f"- 会话：{thread.id}",
        f"- 工作目录：{thread.cwd}",
        f"- 模型：{thread.model or '未记录'}",
        "",
        "---",
        "",
    ]
    path = file_for_safe(thread)
    if path is not None:
        for entry in active_entries(path):
            message = entry.get("message")
            if not isinstance(message, dict):
                continue
            role = message.get("role")
            if role not in {"user", "assistant"}:
                continue
            text, _, tools = message_blocks(message)
            if text.strip():
                heading = "用户" if role == "user" else "助手"
                lines.extend([f"## {heading}", "", text.strip(), ""])
            for tool in tools:
                name = tool.get("name") or "工具"
                lines.append(f"> 工具调用：{name}")
                lines.append("")
    return chr(10).join(lines).rstrip() + chr(10)


# 只打开未归档会话的记录文件并查找正文片段。
def search_messages(
    keyword: str,
    *,
    limit: int = 40,
    per_thread: int = 3,
    max_bytes: int = 8 * 1024 * 1024,
) -> list[dict]:
    needle = keyword.strip().lower()
    if len(needle) < 2:
        return []
    hits: list[dict] = []
    for thread in threads(include_archived=False):
        path = file_for_safe(thread)
        if path is None:
            continue
        try:
            if path.stat().st_size > max_bytes:
                continue
        except OSError:
            continue
        found = 0
        for entry in active_entries(path):
            message = entry.get("message")
            if not isinstance(message, dict):
                continue
            role = message.get("role")
            if role not in {"user", "assistant"}:
                continue
            text, _, _ = message_blocks(message)
            position = text.lower().find(needle)
            if position < 0:
                continue
            snippet = " ".join(text[max(0, position - 40) : position + 80].split())
            hits.append(
                {
                    "id": thread.id,
                    "entry": str(entry.get("id") or ""),
                    "cwd": thread.cwd,
                    "title": thread.title,
                    "role": role,
                    "snippet": snippet,
                }
            )
            found += 1
            if found >= per_thread or len(hits) >= limit:
                break
        if len(hits) >= limit:
            break
    return hits
