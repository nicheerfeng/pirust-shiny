from __future__ import annotations

import json
import os
import sqlite3
import stat
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import BinaryIO, Iterator
from uuid import UUID, uuid4

from pirust_config import ATTACHMENTS, DATA, MAX_FRAME, SESSIONS

PAGE = 35
UPLOAD_NOTE = "\n\n本轮上传文件（按需读取）：\n"
ChainEntry = tuple[str, int, bool]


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
    connection = sqlite3.connect(DATA / "threads.sqlite3", timeout=3)
    connection.row_factory = sqlite3.Row
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def initialize() -> None:
    with database() as connection:
        connection.execute("""CREATE TABLE IF NOT EXISTS threads (
            id TEXT PRIMARY KEY, title TEXT NOT NULL, cwd TEXT NOT NULL,
            model TEXT NOT NULL, thinking TEXT NOT NULL, file TEXT,
            archived INTEGER NOT NULL, updated REAL NOT NULL)""")


def create(cwd: Path, model: str, thinking: str) -> Thread:
    thread = Thread(str(uuid4()), "新会话", str(cwd), model, thinking, None, 0, time.time())
    with database() as connection:
        insert_thread(connection, thread)
    return thread


def insert_thread(connection: sqlite3.Connection, thread: Thread) -> None:
    connection.execute("INSERT INTO threads VALUES (?, ?, ?, ?, ?, ?, ?, ?)", tuple(asdict(thread).values()))


def threads() -> list[Thread]:
    with database() as connection:
        return [Thread(**row) for row in connection.execute("SELECT * FROM threads ORDER BY updated DESC LIMIT 500")]


def get(identity: str) -> Thread:
    with database() as connection:
        row = connection.execute("SELECT * FROM threads WHERE id = ?", (identity,)).fetchone()
    if row is None:
        raise ValueError("会话不存在")
    return Thread(**row)


def update(identity: str, **fields) -> Thread:
    if not fields.keys() <= {"title", "model", "thinking", "file", "archived"}:
        raise ValueError("无效的会话属性")
    fields["updated"] = time.time()
    updates = ", ".join(f"{key} = ?" for key in fields)
    with database() as connection:
        connection.execute(f"UPDATE threads SET {updates} WHERE id = ?", (*fields.values(), identity))
    return get(identity)


def directory(thread: Thread) -> Path:
    if str(UUID(thread.id)) != thread.id:
        raise ValueError("无效的会话标识")
    path = SESSIONS / thread.id
    if path.resolve() != path:
        raise ValueError("会话目录越界")
    return path


def checked_file(thread: Thread, path: Path) -> Path:
    if path.suffix != ".jsonl" or path.parent != directory(thread) or path.resolve() != path:
        raise ValueError("Pi Rust 存档路径越界")
    if not path.is_file():
        raise FileNotFoundError("原生会话文件缺失")
    metadata = path.stat(follow_symlinks=False)
    if getattr(metadata, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("Pi Rust 存档不能是链接")
    with path.open("rb") as handle:
        header = json.loads(handle.readline(65536))
    if not isinstance(header, dict) or header.get("type") != "session" or header.get("id") != thread.id:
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
    """file_for without raising — returns None on any error."""
    try:
        return file_for(thread)
    except Exception:
        return None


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
    return (value if isinstance(value, str) else json.dumps(value, ensure_ascii=False))[:size]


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
        return [{"id": f'tool-{message.get("toolCallId", key)}', "kind": "tool", "title": message.get("toolName", "工具"),
                 "output": text[:12000], "status": "error" if message.get("isError") else "done"}]
    if role not in {"user", "assistant"}:
        return []
    if role == "user" and isinstance(message.get("content"), list):
        count = sum(isinstance(block, dict) and block.get("type") == "image" for block in message["content"])
        if count:
            text += f"\n\n附有 {count} 张图片"
    cards = []
    if text or thinking or message.get("errorMessage"):
        card = {"id": key, "kind": role, "text": text, "thinking": thinking,
                "error": str(message.get("errorMessage") or "")[:2000]}
        if role == "user":
            card["forkEntry"] = key
        cards.append(card)
    for tool in tools:
        cards.append({"id": f'tool-{tool.get("id", key)}', "kind": "tool", "title": tool.get("name", "工具"),
                      "arguments": compact_result(tool.get("arguments"), 5000)})
    return cards


def active_chain(handle: BinaryIO, *, strict: bool = False) -> Iterator[ChainEntry]:
    records: dict[str, tuple[str | None, int, bool]] = {}
    leaf = None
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
        if not isinstance(identity, str) or (parent is not None and not isinstance(parent, str)):
            if strict:
                raise ValueError("原生存档的记录标识无效")
            continue
        if strict and identity in records:
            raise ValueError("原生存档包含重复的记录标识")
        records[identity] = (parent, offset, entry.get("type") in {"message", "compaction"})
        leaf = identity
        if len(records) > 200000:
            raise ValueError("会话记录数量超过历史读取上限")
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
            for card in render_entry(json.loads(handle.readline(MAX_FRAME + 1))):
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
                content = "\n".join(block.get("text", "") for block in content
                                    if isinstance(block, dict) and block.get("type") == "text")
            identity = entry.get("id")
            if content == prompt and isinstance(identity, str):
                matches.append(identity)
                if len(matches) > 1:
                    return None
    return matches[0] if matches else None


def fork(thread: Thread, entry_id: str | None = None) -> tuple[Thread, str | None]:
    source = file_for(thread)
    if source is None:
        raise ValueError("会话尚无原生存档，请在首轮完成后分叉")
    with source.open("rb") as original:
        if os.fstat(original.fileno()).st_size > 128 * 1024 * 1024:
            raise ValueError("原生存档超过 128 MiB，无法分叉")
        header = json.loads(original.readline(65536))
        chain = list(active_chain(original, strict=True))
        chain.reverse()
        if not chain:
            raise ValueError("会话尚无可分叉的历史")
        draft = None
        if entry_id is not None:
            chain, draft = before_prompt(original, chain, entry_id)
        return publish_fork(thread, source, original, header, chain), draft


def before_prompt(handle: BinaryIO, chain: list[ChainEntry], entry_id: str) -> tuple[list[ChainEntry], str]:
    for position, (identity, offset, _) in enumerate(chain):
        if identity != entry_id:
            continue
        handle.seek(offset)
        entry = json.loads(handle.readline(MAX_FRAME + 1))
        message = entry.get("message")
        if entry.get("type") == "message" and isinstance(message, dict) and message.get("role") == "user":
            text, _, _ = message_blocks(message)
            draft, separator, references = text.rpartition(UPLOAD_NOTE)
            if separator and all(is_attachment_reference(line) for line in references.split("\n")):
                text = draft
            return chain[:position], text[:100000]
        break
    raise ValueError("这条用户消息已不在当前分支，请重新打开会话后再试")


def is_attachment_reference(line: str) -> bool:
    _, separator, filename = line.rpartition(" → ")
    return bool(separator and line.startswith("- ") and Path(filename).is_relative_to(ATTACHMENTS))


def publish_fork(thread: Thread, source: Path, original: BinaryIO, header: dict, chain: list[ChainEntry]) -> Thread:
    identity = str(uuid4())
    now = datetime.now(timezone.utc)
    filename = f'{now.strftime("%Y-%m-%dT%H-%M-%S")}_{identity}.jsonl'
    branch = Thread(identity, f"{thread.title[:94]}（分叉）", thread.cwd, thread.model,
                    thread.thinking, filename, 0, now.timestamp())
    target = directory(branch)
    target.mkdir()
    temporary = target / ".pending"
    destination = target / filename
    header.update(id=identity, timestamp=now.isoformat().replace("+00:00", "Z"), parentSession=str(source))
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
