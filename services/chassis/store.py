"""桌面状态层:SQLite 实现 sessions/messages/runs/memory/schedules/inbox。"""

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
  working_dir TEXT NOT NULL DEFAULT '',
  pinned INTEGER NOT NULL DEFAULT 0,
  archived INTEGER NOT NULL DEFAULT 0,
  permission_mode TEXT NOT NULL DEFAULT '',
  provider TEXT NOT NULL DEFAULT '',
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
  attachments_json TEXT NOT NULL DEFAULT '[]',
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
CREATE TABLE IF NOT EXISTS schedules (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  prompt TEXT NOT NULL,
  provider TEXT NOT NULL DEFAULT 'auto',
  working_dir TEXT NOT NULL DEFAULT '',
  interval_minutes INTEGER NOT NULL DEFAULT 0,
  daily_time TEXT NOT NULL DEFAULT '',
  enabled INTEGER NOT NULL DEFAULT 1,
  last_run_at TEXT NOT NULL DEFAULT '',
  next_run_at TEXT NOT NULL DEFAULT '',
  last_status TEXT NOT NULL DEFAULT '',
  session_id TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS inbox_items (
  id TEXT PRIMARY KEY,
  schedule_id TEXT NOT NULL DEFAULT '',
  session_id TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL,
  summary TEXT NOT NULL DEFAULT '',
  content TEXT NOT NULL DEFAULT '',
  unread INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL
);
"""

_MIGRATIONS = {
    "sessions": (
        ("working_dir", "TEXT NOT NULL DEFAULT ''"),
        ("pinned", "INTEGER NOT NULL DEFAULT 0"),
        ("archived", "INTEGER NOT NULL DEFAULT 0"),
        ("permission_mode", "TEXT NOT NULL DEFAULT ''"),
        ("provider", "TEXT NOT NULL DEFAULT ''"),
    ),
    "messages": (
        ("tools_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("attachments_json", "TEXT NOT NULL DEFAULT '[]'"),
    ),
}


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


def _parse_json_list(raw: Any) -> list[dict[str, Any]]:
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


def _session_row(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    item["pinned"] = bool(item.get("pinned", 0))
    item["archived"] = bool(item.get("archived", 0))
    item["workingDir"] = item.get("working_dir") or ""
    item["permissionMode"] = item.get("permission_mode") or ""
    return item


def _msg_row(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    item["tools"] = _parse_json_list(item.pop("tools_json", "[]"))
    item["attachments"] = _parse_json_list(item.pop("attachments_json", "[]"))
    return item


def init_db() -> None:
    with _db(commit=True) as conn:
        conn.executescript(_SCHEMA)
        for table, additions in _MIGRATIONS.items():
            cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
            for col, col_def in additions:
                if col not in cols:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {col_def}")


def list_sessions(limit: int = 100, *, query: str = "", include_archived: bool = False) -> list[dict[str, Any]]:
    clauses, params = [], []
    if not include_archived:
        clauses.append("archived = 0")
    if query.strip():
        clauses.append("(title LIKE ? OR summary LIKE ? OR working_dir LIKE ?)")
        like = f"%{query.strip()}%"
        params.extend([like, like, like])
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    params.append(max(1, min(300, limit)))
    with _db() as conn:
        rows = conn.execute(
            f"SELECT id, title, summary, working_dir, pinned, archived, permission_mode, provider, created_at, updated_at "
            f"FROM sessions {where} ORDER BY pinned DESC, updated_at DESC LIMIT ?",
            params,
        ).fetchall()
        return [_session_row(r) for r in rows]


def create_session(title: str = "新对话", *, working_dir: str = "", permission_mode: str = "", provider: str = "") -> dict[str, Any]:
    now = _utc()
    sid = str(uuid.uuid4())
    cleaned = title.strip() or "新对话"
    with _db(commit=True) as conn:
        conn.execute(
            "INSERT INTO sessions(id, title, summary, working_dir, pinned, archived, permission_mode, provider, created_at, updated_at) "
            "VALUES (?,?,?,?,0,0,?,?,?,?)",
            (sid, cleaned, "", working_dir.strip(), permission_mode.strip(), provider.strip(), now, now),
        )
        row = conn.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
        return _session_row(row)


def get_session(session_id: str) -> dict[str, Any] | None:
    with _db() as conn:
        row = conn.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
        return _session_row(row) if row else None


def update_session(session_id: str, **fields: Any) -> dict[str, Any] | None:
    mapping = {
        "title": ("title", lambda v: str(v or "").strip() or "新对话"),
        "summary": ("summary", lambda v: str(v or "")),
        "working_dir": ("working_dir", lambda v: str(v or "").strip()),
        "workingDir": ("working_dir", lambda v: str(v or "").strip()),
        "pinned": ("pinned", lambda v: 1 if v else 0),
        "archived": ("archived", lambda v: 1 if v else 0),
        "permission_mode": ("permission_mode", lambda v: str(v or "").strip()),
        "permissionMode": ("permission_mode", lambda v: str(v or "").strip()),
        "provider": ("provider", lambda v: str(v or "").strip()),
    }
    updates, params = [], []
    for key, val in fields.items():
        if key in mapping and val is not None:
            col, conv = mapping[key]
            updates.append(f"{col}=?")
            params.append(conv(val))
    if not updates:
        return get_session(session_id)
    updates.append("updated_at=?")
    params.extend([_utc(), session_id])
    with _db(commit=True) as conn:
        conn.execute(f"UPDATE sessions SET {', '.join(updates)} WHERE id=?", params)
        row = conn.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
        return _session_row(row) if row else None


def rename_session(session_id: str, title: str) -> None:
    update_session(session_id, title=title)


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
                "SELECT id, session_id, role, content, thinking, tools_json, attachments_json, created_at "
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
            "SELECT id, session_id, role, content, thinking, tools_json, attachments_json, created_at FROM messages "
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
    attachments: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    tool_list = [t for t in (tools or []) if isinstance(t, dict)]
    att_list = [a for a in (attachments or []) if isinstance(a, dict)]
    now = _utc()
    item = {
        "id": str(uuid.uuid4()), "session_id": session_id, "role": role, "content": content,
        "thinking": thinking or "", "tools": tool_list, "attachments": att_list, "created_at": now,
    }
    with _db(commit=True) as conn:
        conn.execute(
            "INSERT INTO messages(id, session_id, role, content, thinking, tools_json, attachments_json, created_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (item["id"], session_id, role, content, item["thinking"],
             json.dumps(tool_list, ensure_ascii=False), json.dumps(att_list, ensure_ascii=False), now),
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


def list_memory(limit: int = 50, *, query: str = "", kind: str = "") -> list[dict[str, Any]]:
    clauses, params = [], []
    if kind.strip():
        clauses.append("kind = ?")
        params.append(kind.strip())
    if query.strip():
        clauses.append("content LIKE ?")
        params.append(f"%{query.strip()}%")
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    params.append(max(1, min(300, limit)))
    with _db() as conn:
        rows = conn.execute(
            f"SELECT id, kind, content, created_at, updated_at FROM memory {where} ORDER BY updated_at DESC LIMIT ?",
            params,
        ).fetchall()
        return [dict(r) for r in rows]


def upsert_memory(content: str, kind: str = "note") -> dict[str, Any]:
    cleaned = content.strip()
    now = _utc()
    with _db(commit=True) as conn:
        existing = conn.execute("SELECT id, kind, content, created_at, updated_at FROM memory WHERE content=?", (cleaned,)).fetchone()
        if existing:
            conn.execute("UPDATE memory SET kind=?, updated_at=? WHERE id=?", (kind, now, existing["id"]))
            return {**dict(existing), "kind": kind, "updated_at": now}
        item = {"id": str(uuid.uuid4()), "kind": kind, "content": cleaned, "created_at": now, "updated_at": now}
        conn.execute(
            "INSERT INTO memory(id, kind, content, created_at, updated_at) VALUES (?,?,?,?,?)",
            (item["id"], item["kind"], item["content"], now, now),
        )
        return item


def update_memory(memory_id: str, *, content: str | None = None, kind: str | None = None) -> dict[str, Any] | None:
    with _db(commit=True) as conn:
        row = conn.execute("SELECT * FROM memory WHERE id=?", (memory_id,)).fetchone()
        if not row:
            return None
        new_content = content.strip() if content is not None else row["content"]
        new_kind = kind.strip() if kind is not None else row["kind"]
        now = _utc()
        conn.execute("UPDATE memory SET content=?, kind=?, updated_at=? WHERE id=?", (new_content, new_kind, now, memory_id))
        return {**dict(row), "content": new_content, "kind": new_kind, "updated_at": now}


def delete_memory(memory_id: str) -> bool:
    with _db(commit=True) as conn:
        return conn.execute("DELETE FROM memory WHERE id=?", (memory_id,)).rowcount > 0


def get_harness_thread(session_id: str, provider: str) -> str | None:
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


def list_schedules() -> list[dict[str, Any]]:
    with _db() as conn:
        rows = conn.execute("SELECT * FROM schedules ORDER BY created_at DESC").fetchall()
        return [{**dict(r), "enabled": bool(r["enabled"])} for r in rows]


def get_schedule(schedule_id: str) -> dict[str, Any] | None:
    with _db() as conn:
        row = conn.execute("SELECT * FROM schedules WHERE id=?", (schedule_id,)).fetchone()
        return {**dict(row), "enabled": bool(row["enabled"])} if row else None


def create_schedule(
    title: str, prompt: str, *, provider: str = "auto", working_dir: str = "",
    interval_minutes: int = 0, daily_time: str = "", enabled: bool = True, next_run_at: str = "",
) -> dict[str, Any]:
    now = _utc()
    sid = str(uuid.uuid4())
    with _db(commit=True) as conn:
        conn.execute(
            "INSERT INTO schedules(id, title, prompt, provider, working_dir, interval_minutes, daily_time, enabled, next_run_at, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (sid, title.strip(), prompt.strip(), provider.strip() or "auto", working_dir.strip(),
             max(0, int(interval_minutes or 0)), daily_time.strip(), 1 if enabled else 0, next_run_at, now, now),
        )
        row = conn.execute("SELECT * FROM schedules WHERE id=?", (sid,)).fetchone()
        return {**dict(row), "enabled": bool(row["enabled"])}


def update_schedule(schedule_id: str, **fields: Any) -> dict[str, Any] | None:
    allowed = {"title", "prompt", "provider", "working_dir", "interval_minutes", "daily_time", "enabled", "last_run_at", "next_run_at", "last_status", "session_id"}
    updates, params = [], []
    for k, v in fields.items():
        if k in allowed and v is not None:
            updates.append(f"{k}=?")
            params.append((1 if v else 0) if k == "enabled" else v)
    if not updates:
        return get_schedule(schedule_id)
    updates.append("updated_at=?")
    params.extend([_utc(), schedule_id])
    with _db(commit=True) as conn:
        conn.execute(f"UPDATE schedules SET {', '.join(updates)} WHERE id=?", params)
        row = conn.execute("SELECT * FROM schedules WHERE id=?", (schedule_id,)).fetchone()
        return {**dict(row), "enabled": bool(row["enabled"])} if row else None


def delete_schedule(schedule_id: str) -> bool:
    with _db(commit=True) as conn:
        return conn.execute("DELETE FROM schedules WHERE id=?", (schedule_id,)).rowcount > 0


def list_inbox(limit: int = 80) -> list[dict[str, Any]]:
    with _db() as conn:
        rows = conn.execute("SELECT * FROM inbox_items ORDER BY created_at DESC LIMIT ?", (max(1, min(200, limit)),)).fetchall()
        return [{**dict(r), "unread": bool(r["unread"])} for r in rows]


def create_inbox_item(title: str, content: str, *, summary: str = "", schedule_id: str = "", session_id: str = "") -> dict[str, Any]:
    now = _utc()
    iid = str(uuid.uuid4())
    short = summary.strip() or content.strip().replace("\n", " ")[:180]
    with _db(commit=True) as conn:
        conn.execute(
            "INSERT INTO inbox_items(id, schedule_id, session_id, title, summary, content, unread, created_at) VALUES (?,?,?,?,?,?,1,?)",
            (iid, schedule_id, session_id, title.strip(), short, content, now),
        )
        row = conn.execute("SELECT * FROM inbox_items WHERE id=?", (iid,)).fetchone()
        return {**dict(row), "unread": bool(row["unread"])}


def mark_inbox_read(item_id: str, unread: bool = False) -> bool:
    with _db(commit=True) as conn:
        return conn.execute("UPDATE inbox_items SET unread=? WHERE id=?", (1 if unread else 0, item_id)).rowcount > 0


def delete_inbox_item(item_id: str) -> bool:
    with _db(commit=True) as conn:
        return conn.execute("DELETE FROM inbox_items WHERE id=?", (item_id,)).rowcount > 0


def export_path() -> Path:
    return DB_PATH


def purge_empty_sessions() -> int:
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
