from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from chat_transcript import (
    append_process_step,
    entries_to_html,
    normalize_messages,
    now_epoch,
    now_text,
    process_step,
    text_entry,
)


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
        self.service_cache: dict[str, Any] = {}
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
        for service in list(self.service_cache.values()):
            close = getattr(service, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
        self.task_cache.clear()
        self.subagent_watch_cache.clear()
        self.service_cache.clear()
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

    def append_user_message(self, sid: str, text: str, turn_id: object | None = None) -> str:
        # 功能：追加用户消息并标记所属 turn。
        entry = text_entry("user", text, now_text(), turn_id)
        self.message_cache.setdefault(sid, []).append(entry)
        return entries_to_html([entry])

    def append_assistant_token(self, sid: str, token: str, turn_id: object | None = None) -> None:
        # 功能：追加流式助手 token，并保持同一 turn 的消息连续。
        if not token:
            return
        entries = self.message_cache.setdefault(sid, [])
        if sid in self.streamed_sessions and entries and entries[-1].get("role") == "assistant":
            entries[-1]["content"] = f"{entries[-1].get('content') or ''}{token}"
            if turn_id not in (None, ""):
                entries[-1]["turn_id"] = str(turn_id)
            return
        entries.append(text_entry("assistant", token, now_text(), turn_id, "message"))
        self.streamed_sessions.add(sid)

    def finalize_assistant(self, sid: str, content: str, turn_id: object | None = None) -> str:
        # 功能：写入最终助手消息，并标记为 final_answer。
        entries = self.message_cache.setdefault(sid, [])
        if sid in self.streamed_sessions and entries and entries[-1].get("role") == "assistant":
            entries[-1]["content"] = content
            entries[-1]["phase"] = "final_answer"
            if turn_id not in (None, ""):
                entries[-1]["turn_id"] = str(turn_id)
        else:
            entries.append(text_entry("assistant", content, now_text(), turn_id, "final_answer"))
        self.streamed_sessions.discard(sid)
        return entries_to_html([entries[-1]])

    def append_process_event(self, sid: str, turn_id: object, kind: str, content: str, name: str = "") -> None:
        entries = self.message_cache.setdefault(sid, [])
        append_process_step(entries, turn_id, process_step(kind, content, name), open=True, settled=False)

    def settle_process(self, sid: str, turn_id: object) -> None:
        # 功能：结束指定 turn 内所有过程段。
        entries = self.message_cache.setdefault(sid, [])
        key = str(turn_id)
        found = False
        for entry in reversed(entries):
            if entry.get("kind") == "process" and str(entry.get("turn_id") or "") == key:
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
        service = self.service_cache.pop(sid, None)
        if service is not None:
            close = getattr(service, "close", None)
            if callable(close):
                close()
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
        if old_sid in self.service_cache and new_sid not in self.service_cache:
            self.service_cache[new_sid] = self.service_cache.pop(old_sid)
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
