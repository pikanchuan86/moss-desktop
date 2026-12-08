"""桌面状态层:SQLite 实现 sessions/messages/runs/memory。"""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from settings import DB_PATH

_LOCK = threading.Lock()

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL DEFAULT '新对话',
  summary TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL,
  role TEXT NOT NULL,
  content TEXT NOT NULL,
  thinking TEXT NOT NULL DEFAULT '',
  tools_json TEXT NOT NULL DEFAULT '[]',
  created_at TEXT NOT NULL,
  FOREIGN KEY(session_id) REFERENCES sessions(id)
);
CREATE TABLE IF NOT EXISTS runs (
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL,
  status TEXT NOT NULL,
  provider TEXT NOT NULL DEFAULT '',
  model TEXT NOT NULL DEFAULT '',
  duration_ms INTEGER,
  error TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  FOREIGN KEY(session_id) REFERENCES sessions(id)
);
CREATE TABLE IF NOT EXISTS memory (
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL DEFAULT 'note',
  content TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS harness_threads (
  session_id TEXT NOT NULL,
  provider TEXT NOT NULL,
  thread_id TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY(session_id, provider),
  FOREIGN KEY(session_id) REFERENCES sessions(id)
);
"""


def _utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


@contextmanager
def _db(commit: bool = False):
    with _LOCK:
        conn = connect()
        try:
            yield conn
            if commit:
                conn.commit()
        finally:
            conn.close()


def _parse_tools(raw: Any) -> list[dict[str, Any]]:
    if isinstance(raw, list):
        return [t for t in raw if isinstance(t, dict)]
    if isinstance(raw, str) and raw.strip():
        try:
            data = json.loads(raw)
            if isinstance(data, list):
                return [t for t in data if isinstance(t, dict)]
        except Exception:
            return []
    return []


def _msg_row(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    item["tools"] = _parse_tools(item.pop("tools_json", "[]"))
    return item


def init_db() -> None:
    with _db(commit=True) as conn:
        conn.executescript(_SCHEMA)
        cols = {row[1] for row in conn.execute("PRAGMA table_info(messages)").fetchall()}
        if "tools_json" not in cols:
            conn.execute("ALTER TABLE messages ADD COLUMN tools_json TEXT NOT NULL DEFAULT '[]'")


def list_sessions(limit: int = 50) -> list[dict[str, Any]]:
    with _db() as conn:
        rows = conn.execute(
            "SELECT id, title, summary, created_at, updated_at FROM sessions ORDER BY updated_at DESC LIMIT ?",
            (max(1, min(200, limit)),),
        ).fetchall()
        return [dict(r) for r in rows]


def create_session(title: str = "新对话") -> dict[str, Any]:
    now = _utc()
    item = {"id": str(uuid.uuid4()), "title": title.strip() or "新对话", "summary": "", "created_at": now, "updated_at": now}
    with _db(commit=True) as conn:
        conn.execute(
            "INSERT INTO sessions(id, title, summary, created_at, updated_at) VALUES (?,?,?,?,?)",
            (item["id"], item["title"], item["summary"], item["created_at"], item["updated_at"]),
        )
    return item


def get_session(session_id: str) -> dict[str, Any] | None:
    with _db() as conn:
        row = conn.execute("SELECT id, title, summary, created_at, updated_at FROM sessions WHERE id=?", (session_id,)).fetchone()
        return dict(row) if row else None


def rename_session(session_id: str, title: str) -> None:
    with _db(commit=True) as conn:
        conn.execute("UPDATE sessions SET title=?, updated_at=? WHERE id=?", (title.strip() or "新对话", _utc(), session_id))


def delete_session(session_id: str) -> None:
    with _db(commit=True) as conn:
        for table, col in (("messages", "session_id"), ("runs", "session_id"), ("harness_threads", "session_id"), ("sessions", "id")):
            conn.execute(f"DELETE FROM {table} WHERE {col}=?", (session_id,))


def delete_message(message_id: str) -> bool:
    with _db(commit=True) as conn:
        return conn.execute("DELETE FROM messages WHERE id=?", (message_id,)).rowcount > 0


def pop_trailing_assistants(session_id: str) -> list[dict[str, Any]]:
    """删除会话末尾连续的 assistant 消息,返回被删项。"""
    removed: list[dict[str, Any]] = []
    with _db(commit=True) as conn:
        while True:
            row = conn.execute(
                "SELECT id, session_id, role, content, thinking, tools_json, created_at "
                "FROM messages WHERE session_id=? ORDER BY created_at DESC LIMIT 1",
                (session_id,),
            ).fetchone()
            if not row or row["role"] != "assistant":
                break
            item = _msg_row(row)
            conn.execute("DELETE FROM messages WHERE id=?", (item["id"],))
            removed.append(item)
        if removed:
            conn.execute("UPDATE sessions SET updated_at=? WHERE id=?", (_utc(), session_id))
    return removed


def list_messages(session_id: str, limit: int = 200) -> list[dict[str, Any]]:
    with _db() as conn:
        rows = conn.execute(
            "SELECT id, session_id, role, content, thinking, tools_json, created_at FROM messages "
            "WHERE session_id=? ORDER BY created_at ASC LIMIT ?",
            (session_id, max(1, min(500, limit))),
        ).fetchall()
        return [_msg_row(r) for r in rows]


def add_message(
    session_id: str,
    role: str,
    content: str,
    thinking: str = "",
    tools: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    tool_list = [t for t in (tools or []) if isinstance(t, dict)]
    now = _utc()
    item = {
        "id": str(uuid.uuid4()), "session_id": session_id, "role": role,
        "content": content, "thinking": thinking or "", "tools": tool_list, "created_at": now,
    }
    with _db(commit=True) as conn:
        conn.execute(
            "INSERT INTO messages(id, session_id, role, content, thinking, tools_json, created_at) VALUES (?,?,?,?,?,?,?)",
            (item["id"], session_id, role, content, item["thinking"], json.dumps(tool_list, ensure_ascii=False), now),
        )
        title_touch = content.strip().replace("\n", " ")[:28]
        if role == "user" and title_touch:
            conn.execute(
                "UPDATE sessions SET updated_at=?, title=CASE WHEN title='新对话' THEN ? ELSE title END WHERE id=?",
                (_utc(), title_touch, session_id),
            )
        else:
            conn.execute("UPDATE sessions SET updated_at=? WHERE id=?", (_utc(), session_id))
    return item


def create_run(session_id: str, provider: str, model: str) -> str:
    run_id = str(uuid.uuid4())
    with _db(commit=True) as conn:
        conn.execute(
            "INSERT INTO runs(id, session_id, status, provider, model, created_at) VALUES (?,?,?,?,?,?)",
            (run_id, session_id, "running", provider, model, _utc()),
        )
    return run_id


def get_run(run_id: str) -> dict[str, Any] | None:
    with _db() as conn:
        row = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        return dict(row) if row else None


def finish_run(run_id: str, status: str, duration_ms: int | None = None, error: str = "") -> None:
    with _db(commit=True) as conn:
        conn.execute("UPDATE runs SET status=?, duration_ms=?, error=? WHERE id=?", (status, duration_ms, error[:500], run_id))


def list_memory(limit: int = 50) -> list[dict[str, Any]]:
    with _db() as conn:
        rows = conn.execute(
            "SELECT id, kind, content, created_at, updated_at FROM memory ORDER BY updated_at DESC LIMIT ?",
            (max(1, min(200, limit)),),
        ).fetchall()
        return [dict(r) for r in rows]


def upsert_memory(content: str, kind: str = "note") -> dict[str, Any]:
    now = _utc()
    item = {"id": str(uuid.uuid4()), "kind": kind, "content": content.strip(), "created_at": now, "updated_at": now}
    with _db(commit=True) as conn:
        conn.execute(
            "INSERT INTO memory(id, kind, content, created_at, updated_at) VALUES (?,?,?,?,?)",
            (item["id"], item["kind"], item["content"], now, now),
        )
    return item


def get_harness_thread(session_id: str, provider: str) -> str | None:
    """返回 MOSS 会话对应的外部 harness thread。"""
    with _db() as conn:
        row = conn.execute("SELECT thread_id FROM harness_threads WHERE session_id=? AND provider=?", (session_id, provider)).fetchone()
        return str(row["thread_id"]) if row else None


def upsert_harness_thread(session_id: str, provider: str, thread_id: str) -> None:
    now = _utc()
    with _db(commit=True) as conn:
        conn.execute(
            "INSERT INTO harness_threads(session_id, provider, thread_id, created_at, updated_at) VALUES (?,?,?,?,?) "
            "ON CONFLICT(session_id, provider) DO UPDATE SET thread_id=excluded.thread_id, updated_at=excluded.updated_at",
            (session_id, provider, thread_id, now, now),
        )


def delete_harness_thread(session_id: str, provider: str) -> None:
    with _db(commit=True) as conn:
        conn.execute("DELETE FROM harness_threads WHERE session_id=? AND provider=?", (session_id, provider))


def export_path() -> Path:
    return DB_PATH


def purge_empty_sessions() -> int:
    """删除没有任何消息的会话。"""
    with _db(commit=True) as conn:
        ids = [
            r["id"] for r in conn.execute(
                "SELECT s.id FROM sessions s LEFT JOIN messages m ON m.session_id=s.id GROUP BY s.id HAVING COUNT(m.id)=0"
            ).fetchall()
        ]
        for sid in ids:
            for table, col in (("runs", "session_id"), ("harness_threads", "session_id"), ("sessions", "id")):
                conn.execute(f"DELETE FROM {table} WHERE {col}=?", (sid,))
        return len(ids)


def session_message_counts(session_ids: list[str]) -> dict[str, int]:
    if not session_ids:
        return {}
    with _db() as conn:
        qmarks = ",".join("?" for _ in session_ids)
        rows = conn.execute(
            f"SELECT session_id, COUNT(*) AS n FROM messages WHERE session_id IN ({qmarks}) GROUP BY session_id",
            session_ids,
        ).fetchall()
        return {r["session_id"]: int(r["n"]) for r in rows}
