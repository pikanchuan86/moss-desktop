"""桌面状态层:SQLite 实现 sessions/messages/runs/memory。"""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from settings import DB_PATH

_LOCK = threading.Lock()


def _utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with _LOCK:
        conn = connect()
        try:
            conn.executescript(
                """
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
                """
            )
            conn.commit()
        finally:
            conn.close()


def list_sessions(limit: int = 50) -> list[dict[str, Any]]:
    with _LOCK:
        conn = connect()
        try:
            rows = conn.execute(
                "SELECT id, title, summary, created_at, updated_at FROM sessions "
                "ORDER BY updated_at DESC LIMIT ?",
                (max(1, min(200, limit)),),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def create_session(title: str = "新对话") -> dict[str, Any]:
    now = _utc()
    item = {
        "id": str(uuid.uuid4()),
        "title": title.strip() or "新对话",
        "summary": "",
        "created_at": now,
        "updated_at": now,
    }
    with _LOCK:
        conn = connect()
        try:
            conn.execute(
                "INSERT INTO sessions(id, title, summary, created_at, updated_at) VALUES (?,?,?,?,?)",
                (item["id"], item["title"], item["summary"], item["created_at"], item["updated_at"]),
            )
            conn.commit()
        finally:
            conn.close()
    return item


def get_session(session_id: str) -> dict[str, Any] | None:
    with _LOCK:
        conn = connect()
        try:
            row = conn.execute(
                "SELECT id, title, summary, created_at, updated_at FROM sessions WHERE id=?",
                (session_id,),
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()


def rename_session(session_id: str, title: str) -> None:
    with _LOCK:
        conn = connect()
        try:
            conn.execute(
                "UPDATE sessions SET title=?, updated_at=? WHERE id=?",
                (title.strip() or "新对话", _utc(), session_id),
            )
            conn.commit()
        finally:
            conn.close()


def delete_session(session_id: str) -> None:
    with _LOCK:
        conn = connect()
        try:
            conn.execute("DELETE FROM messages WHERE session_id=?", (session_id,))
            conn.execute("DELETE FROM runs WHERE session_id=?", (session_id,))
            conn.execute("DELETE FROM sessions WHERE id=?", (session_id,))
            conn.commit()
        finally:
            conn.close()


def list_messages(session_id: str, limit: int = 200) -> list[dict[str, Any]]:
    with _LOCK:
        conn = connect()
        try:
            rows = conn.execute(
                "SELECT id, session_id, role, content, thinking, created_at FROM messages "
                "WHERE session_id=? ORDER BY created_at ASC LIMIT ?",
                (session_id, max(1, min(500, limit))),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def add_message(session_id: str, role: str, content: str, thinking: str = "") -> dict[str, Any]:
    item = {
        "id": str(uuid.uuid4()),
        "session_id": session_id,
        "role": role,
        "content": content,
        "thinking": thinking or "",
        "created_at": _utc(),
    }
    with _LOCK:
        conn = connect()
        try:
            conn.execute(
                "INSERT INTO messages(id, session_id, role, content, thinking, created_at) "
                "VALUES (?,?,?,?,?,?)",
                (
                    item["id"],
                    item["session_id"],
                    item["role"],
                    item["content"],
                    item["thinking"],
                    item["created_at"],
                ),
            )
            title_touch = content.strip().replace("\n", " ")[:28]
            if role == "user" and title_touch:
                conn.execute(
                    "UPDATE sessions SET updated_at=?, title=CASE WHEN title='新对话' THEN ? ELSE title END WHERE id=?",
                    (_utc(), title_touch, session_id),
                )
            else:
                conn.execute(
                    "UPDATE sessions SET updated_at=? WHERE id=?",
                    (_utc(), session_id),
                )
            conn.commit()
        finally:
            conn.close()
    return item


def create_run(session_id: str, provider: str, model: str) -> str:
    run_id = str(uuid.uuid4())
    with _LOCK:
        conn = connect()
        try:
            conn.execute(
                "INSERT INTO runs(id, session_id, status, provider, model, created_at) "
                "VALUES (?,?,?,?,?,?)",
                (run_id, session_id, "running", provider, model, _utc()),
            )
            conn.commit()
        finally:
            conn.close()
    return run_id


def finish_run(run_id: str, status: str, duration_ms: int | None = None, error: str = "") -> None:
    with _LOCK:
        conn = connect()
        try:
            conn.execute(
                "UPDATE runs SET status=?, duration_ms=?, error=? WHERE id=?",
                (status, duration_ms, error[:500], run_id),
            )
            conn.commit()
        finally:
            conn.close()


def list_memory(limit: int = 50) -> list[dict[str, Any]]:
    with _LOCK:
        conn = connect()
        try:
            rows = conn.execute(
                "SELECT id, kind, content, created_at, updated_at FROM memory "
                "ORDER BY updated_at DESC LIMIT ?",
                (max(1, min(200, limit)),),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def upsert_memory(content: str, kind: str = "note") -> dict[str, Any]:
    now = _utc()
    item = {
        "id": str(uuid.uuid4()),
        "kind": kind,
        "content": content.strip(),
        "created_at": now,
        "updated_at": now,
    }
    with _LOCK:
        conn = connect()
        try:
            conn.execute(
                "INSERT INTO memory(id, kind, content, created_at, updated_at) VALUES (?,?,?,?,?)",
                (item["id"], item["kind"], item["content"], item["created_at"], item["updated_at"]),
            )
            conn.commit()
        finally:
            conn.close()
    return item


def export_path() -> Path:
    return DB_PATH
