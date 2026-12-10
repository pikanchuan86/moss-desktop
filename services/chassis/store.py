"""特劳特云端状态层：多用户严格隔离的 SQLite 状态库（含用户/会话/记忆/知识库/竞品/情报/值班/收件箱）。"""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import settings

_LOCK = threading.Lock()

_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id TEXT PRIMARY KEY,
  email TEXT NOT NULL UNIQUE,
  name TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'member',
  password_hash TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL,
  title TEXT NOT NULL DEFAULT '新营销任务',
  summary TEXT NOT NULL DEFAULT '',
  pinned INTEGER NOT NULL DEFAULT 0,
  archived INTEGER NOT NULL DEFAULT 0,
  provider TEXT NOT NULL DEFAULT 'auto',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL,
  user_id TEXT NOT NULL,
  role TEXT NOT NULL,
  content TEXT NOT NULL,
  thinking TEXT NOT NULL DEFAULT '',
  tools_json TEXT NOT NULL DEFAULT '[]',
  attachments_json TEXT NOT NULL DEFAULT '[]',
  citations_json TEXT NOT NULL DEFAULT '[]',
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL,
  user_id TEXT NOT NULL,
  status TEXT NOT NULL,
  provider TEXT NOT NULL DEFAULT '',
  model TEXT NOT NULL DEFAULT '',
  duration_ms INTEGER,
  error TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS memory (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'note',
  content TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS knowledge_items (
  id TEXT PRIMARY KEY,
  category TEXT NOT NULL DEFAULT 'methodology',
  title TEXT NOT NULL,
  content TEXT NOT NULL,
  source TEXT NOT NULL DEFAULT '',
  tags_json TEXT NOT NULL DEFAULT '[]',
  status TEXT NOT NULL DEFAULT 'draft',
  author_id TEXT NOT NULL DEFAULT '',
  approved_by TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS competitors (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  category TEXT NOT NULL DEFAULT '',
  website TEXT NOT NULL DEFAULT '',
  positioning TEXT NOT NULL DEFAULT '',
  strengths TEXT NOT NULL DEFAULT '',
  weaknesses TEXT NOT NULL DEFAULT '',
  watch_points TEXT NOT NULL DEFAULT '',
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sources (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'rss',
  url TEXT NOT NULL,
  keywords_json TEXT NOT NULL DEFAULT '[]',
  enabled INTEGER NOT NULL DEFAULT 1,
  health TEXT NOT NULL DEFAULT 'unknown',
  last_ok_at TEXT NOT NULL DEFAULT '',
  last_error TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS intel_items (
  id TEXT PRIMARY KEY,
  source_id TEXT NOT NULL DEFAULT '',
  source_name TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL,
  url TEXT NOT NULL DEFAULT '',
  content TEXT NOT NULL,
  content_hash TEXT NOT NULL UNIQUE,
  published_at TEXT NOT NULL DEFAULT '',
  fetched_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS intel_insights (
  id TEXT PRIMARY KEY,
  intel_id TEXT NOT NULL,
  relevance_score INTEGER NOT NULL DEFAULT 50,
  severity TEXT NOT NULL DEFAULT 'daily',
  summary TEXT NOT NULL,
  so_what TEXT NOT NULL DEFAULT '',
  actions_json TEXT NOT NULL DEFAULT '[]',
  citations_json TEXT NOT NULL DEFAULT '[]',
  gate_status TEXT NOT NULL DEFAULT 'passed',
  gate_report_json TEXT NOT NULL DEFAULT '{}',
  review_status TEXT NOT NULL DEFAULT 'published',
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS schedules (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL,
  title TEXT NOT NULL,
  prompt TEXT NOT NULL,
  job_type TEXT NOT NULL DEFAULT 'chat',
  provider TEXT NOT NULL DEFAULT 'auto',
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
  user_id TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'report',
  schedule_id TEXT NOT NULL DEFAULT '',
  session_id TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL,
  summary TEXT NOT NULL DEFAULT '',
  content TEXT NOT NULL DEFAULT '',
  citations_json TEXT NOT NULL DEFAULT '[]',
  unread INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL
);
"""

_DEFAULT_KNOWLEDGE = (
    (
        "methodology",
        "STP 定位与差异化价值主张框架",
        "做任何市场策略前必须先回答四问：\n"
        "1. Segmentation（细分）：谁是真正愿意付费/转化的高潜人群？\n"
        "2. Targeting（目标）：现阶段只打哪一个最痛的切口，放弃哪些伪需求？\n"
        "3. Positioning（定位）：相对头号竞品，我们唯一的不可替代差异点是什么？\n"
        "4. Proof（信任状）：有什么可验证的数据、案例或体验证明这个差异点是真的？",
        "特劳特内置营销方法论",
        ["定位", "STP", "策略", "差异化"],
    ),
    (
        "sop",
        "竞品拆解五维分析 SOP",
        "拆解竞品绝不能只抄功能清单，必须输出五维结论：\n"
        "1. 流量来源与获客漏斗（内容/投放/渠道/裂变占比）；\n"
        "2. 核心卖点与话术演变（近 90 天主推心智变化）；\n"
        "3. 定价与商业化钩子（首单/会员/复购设计）；\n"
        "4. 用户真实槽点与差评聚类（可切入的反击点）；\n"
        "5. So What（与我何干）：建议我方在 2 周内落地的 2–3 个具体动作。",
        "特劳特内置营销 SOP",
        ["竞品", "拆解", "增长", "SOP"],
    ),
    (
        "sop",
        "爆款内容与投放素材黄金结构",
        "前 3 秒/首句决定 80% 完播与点击：\n"
        "- Hook（痛点反差/反常识结论/具体数字场景）→\n"
        "- Proof（真实案例/对比实测/数据截图，杜绝空洞形容词）→\n"
        "- Mechanism（一句话讲清为什么有效）→\n"
        "- CTA（低门槛单一行动号召）。\n"
        "发布前必须过三层安检：事实可溯源、数字一致、无广告法极限词。",
        "特劳特内置内容规范",
        ["文案", "内容", "转化", "投放"],
    ),
    (
        "methodology",
        "借势十维心法与破圈三化模型",
        "核心原则：顺势是资源充足者的被动向上，借势是起步/挑战者的主动出击——先借后造、借用认知而非从零教育市场。\n"
        "1. 十维借势扫描：借定势（价格与认知锚点）、借万物（文化IP/外部资源）、借噪声（差异化声量）、借感性（情绪张力与去爹味）、借趋势（顺周期不盲目扩张）、借杠杆（把可控缺点变成记忆点）、借对手（借黑粉与可控争议放大话题）、借智慧（脑力替代蛮力）、借偏见（利用真实消费人性）、借视角（高维俯视）。\n"
        "2. 破圈三化对抗三大痛点：\n"
        "   - 创意绝对化 → 对抗媒介粉尘化（一眼看懂、15字语言钉 + 视觉锤）；\n"
        "   - 价值观开放化 → 对抗信息茧房化（包容多元或温和挑衅的开放议题）；\n"
        "   - 危机/争议主动化 → 对抗舆论被动化（守住法律底线，72小时引爆—发酵—收割闭环）。",
        "特劳特内置实战方法论",
        ["借势", "破圈", "创意", "传播"],
    ),
    (
        "methodology",
        "消费心智三把钥匙、六视角体检与小众红线",
        "1. 打开消费者钱包的三把钥匙：\n"
        "   - 利益（占便宜）：阶梯式优惠，首单让利最大以降低尝试门槛；\n"
        "   - 尊重（显得聪明）：用懂行、专业、限量或圈层符号提供智力优越感；\n"
        "   - 习惯（指名购买）：绑定早餐/通勤/睡前等高频场景并配合提醒机制固化复购。\n"
        "2. 六视角项目体检：上帝视角（周期安全）、社会视角（替代旧行业强度）、经济视角（利润率与模式先进性）、文化视角（引发讨论与争议度）、老板视角（危机感与稀缺性）、用户视角（讨厌却离不开的强刚需）。\n"
        "3. 小众创业红线：小众容易脱离群众且难起规模，因此小众只能做 To B 或高净值人群（用壁垒卖高价）；「又小众又便宜」几乎必死。",
        "特劳特内置实战方法论",
        ["消费心智", "定价", "小众", "商业体检"],
    ),
    (
        "methodology",
        "主角破局：杠杆四件套、三段报价与事件营销三招",
        "商业闭环：流量 → 心流 → 人流 → 现金 → 名望 → 财富。谁成为用户心智的「主角」，谁就在价值链顶端拿大头。\n"
        "1. 杠杆四件套：大脑墙（找心理防线突破口）+ 金句钉（≤15字高频金句）+ 共鸣网（短视频/社群/线下协同）+ 利他金（先免费输出70%干货建「条件反射」）。\n"
        "2. 人设与表达：真实小缺点比完美人设更有记忆点；恰到好处的「刺痛感」比廉价迎合更刻骨铭心。\n"
        "3. 三段式报价与客户筛选：成本计价（最易被压价）→ 拆分计价（价值显性化）→ 稀缺门槛计价（高商誉反向筛选优质客户、过滤内耗需求）。\n"
        "4. 事件营销三招与心智货币：聚焦（7秒记住一句话/一画面）→ 放大（高频或中心化饱和打穿）→ 重复（对抗遗忘），让品牌/个人名字被人反复提及，成为可流通的「心智货币」（沿被羡慕 → 被喜爱 → 被尊敬三重境界跃迁）。",
        "特劳特内置实战方法论",
        ["主角", "报价", "事件营销", "个人IP", "商业模式"],
    ),
)


def _utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def connect() -> sqlite3.Connection:
    settings.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(settings.DB_PATH), check_same_thread=False)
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


def _parse_json(raw: Any, default):
    if isinstance(raw, type(default)):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            data = json.loads(raw)
            if isinstance(data, type(default)):
                return data
        except Exception:
            return default
    return default


def init_db() -> None:
    with _db(commit=True) as conn:
        conn.executescript(_SCHEMA)
        now = _utc()
        for cat, title, content, source, tags in _DEFAULT_KNOWLEDGE:
            exists = conn.execute(
                "SELECT 1 FROM knowledge_items WHERE author_id='system' AND title=? LIMIT 1",
                (title,),
            ).fetchone()
            if not exists:
                conn.execute(
                    "INSERT INTO knowledge_items(id, category, title, content, source, tags_json, status, author_id, approved_by, created_at, updated_at) "
                    "VALUES (?,?,?,?,?,?,'approved','system','system',?,?)",
                    (str(uuid.uuid4()), cat, title, content, source, json.dumps(tags, ensure_ascii=False), now, now),
                )


# ---------------------------------------------------------------- Users


def user_count() -> int:
    with _db() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0])


def create_user(email: str, name: str, password_hash: str, role: str = "member") -> dict[str, Any]:
    now = _utc()
    uid = str(uuid.uuid4())
    clean_email = email.strip().lower()
    clean_name = name.strip() or clean_email.split("@")[0]
    with _db(commit=True) as conn:
        conn.execute(
            "INSERT INTO users(id, email, name, role, password_hash, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
            (uid, clean_email, clean_name, role, password_hash, now, now),
        )
        row = conn.execute("SELECT id, email, name, role, created_at, updated_at FROM users WHERE id=?", (uid,)).fetchone()
        return dict(row)


def get_user_by_email(email: str) -> dict[str, Any] | None:
    with _db() as conn:
        row = conn.execute("SELECT * FROM users WHERE email=?", (email.strip().lower(),)).fetchone()
        return dict(row) if row else None


def get_user(user_id: str) -> dict[str, Any] | None:
    with _db() as conn:
        row = conn.execute("SELECT id, email, name, role, created_at, updated_at FROM users WHERE id=?", (user_id,)).fetchone()
        return dict(row) if row else None


def list_users() -> list[dict[str, Any]]:
    with _db() as conn:
        rows = conn.execute("SELECT id, email, name, role, created_at, updated_at FROM users ORDER BY created_at ASC").fetchall()
        return [dict(r) for r in rows]


def update_user_role(user_id: str, role: str) -> dict[str, Any] | None:
    if role not in {"member", "editor", "admin"}:
        raise ValueError("角色必须为 member / editor / admin")
    with _db(commit=True) as conn:
        conn.execute("UPDATE users SET role=?, updated_at=? WHERE id=?", (role, _utc(), user_id))
        row = conn.execute("SELECT id, email, name, role, created_at, updated_at FROM users WHERE id=?", (user_id,)).fetchone()
        return dict(row) if row else None


# ---------------------------------------------------------------- Sessions & Messages (user-scoped!)


def _session_row(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    item["pinned"] = bool(item.get("pinned", 0))
    item["archived"] = bool(item.get("archived", 0))
    return item


def _msg_row(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    item["tools"] = _parse_json(item.pop("tools_json", "[]"), [])
    item["attachments"] = _parse_json(item.pop("attachments_json", "[]"), [])
    item["citations"] = _parse_json(item.pop("citations_json", "[]"), [])
    return item


def list_sessions(user_id: str, limit: int = 100, *, query: str = "", include_archived: bool = False) -> list[dict[str, Any]]:
    clauses, params = ["user_id = ?"], [user_id]
    if not include_archived:
        clauses.append("archived = 0")
    if query.strip():
        clauses.append("(title LIKE ? OR summary LIKE ?)")
        like = f"%{query.strip()}%"
        params.extend([like, like])
    params.append(max(1, min(300, limit)))
    with _db() as conn:
        rows = conn.execute(
            f"SELECT * FROM sessions WHERE {' AND '.join(clauses)} ORDER BY pinned DESC, updated_at DESC LIMIT ?",
            params,
        ).fetchall()
        return [_session_row(r) for r in rows]


def create_session(user_id: str, title: str = "新营销任务", *, provider: str = "auto") -> dict[str, Any]:
    now = _utc()
    sid = str(uuid.uuid4())
    with _db(commit=True) as conn:
        conn.execute(
            "INSERT INTO sessions(id, user_id, title, summary, pinned, archived, provider, created_at, updated_at) VALUES (?,?,?,?,0,0,?,?,?)",
            (sid, user_id, title.strip() or "新营销任务", "", provider.strip() or "auto", now, now),
        )
        return _session_row(conn.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone())


def get_session(user_id: str, session_id: str) -> dict[str, Any] | None:
    with _db() as conn:
        row = conn.execute("SELECT * FROM sessions WHERE id=? AND user_id=?", (session_id, user_id)).fetchone()
        return _session_row(row) if row else None


def update_session(user_id: str, session_id: str, **fields: Any) -> dict[str, Any] | None:
    mapping = {
        "title": ("title", lambda v: str(v or "").strip() or "新营销任务"),
        "summary": ("summary", lambda v: str(v or "")),
        "pinned": ("pinned", lambda v: 1 if v else 0),
        "archived": ("archived", lambda v: 1 if v else 0),
        "provider": ("provider", lambda v: str(v or "").strip() or "auto"),
    }
    updates, params = [], []
    for k, v in fields.items():
        if k in mapping and v is not None:
            col, conv = mapping[k]
            updates.append(f"{col}=?")
            params.append(conv(v))
    if not updates:
        return get_session(user_id, session_id)
    updates.append("updated_at=?")
    params.extend([_utc(), session_id, user_id])
    with _db(commit=True) as conn:
        conn.execute(f"UPDATE sessions SET {', '.join(updates)} WHERE id=? AND user_id=?", params)
        row = conn.execute("SELECT * FROM sessions WHERE id=? AND user_id=?", (session_id, user_id)).fetchone()
        return _session_row(row) if row else None


def delete_session(user_id: str, session_id: str) -> bool:
    with _db(commit=True) as conn:
        if not conn.execute("SELECT 1 FROM sessions WHERE id=? AND user_id=?", (session_id, user_id)).fetchone():
            return False
        conn.execute("DELETE FROM messages WHERE session_id=? AND user_id=?", (session_id, user_id))
        conn.execute("DELETE FROM runs WHERE session_id=? AND user_id=?", (session_id, user_id))
        conn.execute("DELETE FROM sessions WHERE id=? AND user_id=?", (session_id, user_id))
        return True


def pop_trailing_assistants(user_id: str, session_id: str) -> list[dict[str, Any]]:
    removed = []
    with _db(commit=True) as conn:
        while True:
            row = conn.execute(
                "SELECT * FROM messages WHERE session_id=? AND user_id=? ORDER BY created_at DESC LIMIT 1",
                (session_id, user_id),
            ).fetchone()
            if not row or row["role"] != "assistant":
                break
            item = _msg_row(row)
            conn.execute("DELETE FROM messages WHERE id=? AND user_id=?", (item["id"], user_id))
            removed.append(item)
        if removed:
            conn.execute("UPDATE sessions SET updated_at=? WHERE id=? AND user_id=?", (_utc(), session_id, user_id))
    return removed


def list_messages(user_id: str, session_id: str, limit: int = 200) -> list[dict[str, Any]]:
    with _db() as conn:
        rows = conn.execute(
            "SELECT * FROM messages WHERE session_id=? AND user_id=? ORDER BY created_at ASC LIMIT ?",
            (session_id, user_id, max(1, min(500, limit))),
        ).fetchall()
        return [_msg_row(r) for r in rows]


def add_message(
    user_id: str, session_id: str, role: str, content: str,
    thinking: str = "", tools: list[dict] | None = None, attachments: list[dict] | None = None, citations: list[dict] | None = None,
) -> dict[str, Any]:
    now = _utc()
    mid = str(uuid.uuid4())
    tool_list = [t for t in (tools or []) if isinstance(t, dict)]
    att_list = [a for a in (attachments or []) if isinstance(a, dict)]
    cit_list = [c for c in (citations or []) if isinstance(c, dict)]
    with _db(commit=True) as conn:
        conn.execute(
            "INSERT INTO messages(id, session_id, user_id, role, content, thinking, tools_json, attachments_json, citations_json, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (mid, session_id, user_id, role, content, thinking or "",
             json.dumps(tool_list, ensure_ascii=False), json.dumps(att_list, ensure_ascii=False),
             json.dumps(cit_list, ensure_ascii=False), now),
        )
        title_touch = content.strip().replace("\n", " ")[:28]
        if role == "user" and title_touch:
            conn.execute(
                "UPDATE sessions SET updated_at=?, title=CASE WHEN title='新营销任务' THEN ? ELSE title END WHERE id=? AND user_id=?",
                (_utc(), title_touch, session_id, user_id),
            )
        else:
            conn.execute("UPDATE sessions SET updated_at=? WHERE id=? AND user_id=?", (_utc(), session_id, user_id))
    return {"id": mid, "session_id": session_id, "user_id": user_id, "role": role, "content": content, "thinking": thinking or "", "tools": tool_list, "attachments": att_list, "citations": cit_list, "created_at": now}


def create_run(user_id: str, session_id: str, provider: str, model: str) -> str:
    rid = str(uuid.uuid4())
    with _db(commit=True) as conn:
        conn.execute(
            "INSERT INTO runs(id, session_id, user_id, status, provider, model, created_at) VALUES (?,?,?,?,?,?,?)",
            (rid, session_id, user_id, "running", provider, model, _utc()),
        )
    return rid


def get_run(user_id: str, run_id: str) -> dict[str, Any] | None:
    with _db() as conn:
        row = conn.execute("SELECT * FROM runs WHERE id=? AND user_id=?", (run_id, user_id)).fetchone()
        return dict(row) if row else None


def finish_run(run_id: str, status: str, duration_ms: int | None = None, error: str = "") -> None:
    with _db(commit=True) as conn:
        conn.execute("UPDATE runs SET status=?, duration_ms=?, error=? WHERE id=?", (status, duration_ms, error[:500], run_id))


def session_message_counts(user_id: str, session_ids: list[str]) -> dict[str, int]:
    if not session_ids:
        return {}
    with _db() as conn:
        qm = ",".join("?" for _ in session_ids)
        rows = conn.execute(
            f"SELECT session_id, COUNT(*) AS n FROM messages WHERE user_id=? AND session_id IN ({qm}) GROUP BY session_id",
            [user_id, *session_ids],
        ).fetchall()
        return {r["session_id"]: int(r["n"]) for r in rows}


# ---------------------------------------------------------------- Memory (strict user namespace!)


def list_memory(user_id: str, limit: int = 80, *, query: str = "", kind: str = "") -> list[dict[str, Any]]:
    clauses, params = ["user_id = ?"], [user_id]
    if kind.strip():
        clauses.append("kind = ?")
        params.append(kind.strip())
    if query.strip():
        clauses.append("content LIKE ?")
        params.append(f"%{query.strip()}%")
    params.append(max(1, min(300, limit)))
    with _db() as conn:
        rows = conn.execute(
            f"SELECT id, user_id, kind, content, created_at, updated_at FROM memory WHERE {' AND '.join(clauses)} ORDER BY updated_at DESC LIMIT ?",
            params,
        ).fetchall()
        return [dict(r) for r in rows]


def upsert_memory(user_id: str, content: str, kind: str = "note") -> dict[str, Any]:
    cleaned = content.strip()
    now = _utc()
    with _db(commit=True) as conn:
        existing = conn.execute("SELECT * FROM memory WHERE user_id=? AND content=?", (user_id, cleaned)).fetchone()
        if existing:
            conn.execute("UPDATE memory SET kind=?, updated_at=? WHERE id=?", (kind, now, existing["id"]))
            return {**dict(existing), "kind": kind, "updated_at": now}
        item = {"id": str(uuid.uuid4()), "user_id": user_id, "kind": kind, "content": cleaned, "created_at": now, "updated_at": now}
        conn.execute("INSERT INTO memory(id, user_id, kind, content, created_at, updated_at) VALUES (?,?,?,?,?,?)",
                     (item["id"], user_id, kind, cleaned, now, now))
        return item


def delete_memory(user_id: str, memory_id: str) -> bool:
    with _db(commit=True) as conn:
        return conn.execute("DELETE FROM memory WHERE id=? AND user_id=?", (memory_id, user_id)).rowcount > 0


# ---------------------------------------------------------------- Knowledge & Competitors (shared team assets)


def _knowledge_row(r: sqlite3.Row) -> dict[str, Any]:
    item = dict(r)
    item["tags"] = _parse_json(item.pop("tags_json", "[]"), [])
    return item


def list_knowledge(*, status: str = "", category: str = "", query: str = "", limit: int = 100) -> list[dict[str, Any]]:
    clauses, params = [], []
    if status.strip():
        clauses.append("status = ?")
        params.append(status.strip())
    if category.strip():
        clauses.append("category = ?")
        params.append(category.strip())
    if query.strip():
        like = f"%{query.strip()}%"
        clauses.append("(title LIKE ? OR content LIKE ? OR tags_json LIKE ?)")
        params.extend([like, like, like])
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    params.append(max(1, min(300, limit)))
    with _db() as conn:
        rows = conn.execute(f"SELECT * FROM knowledge_items {where} ORDER BY updated_at DESC LIMIT ?", params).fetchall()
        return [_knowledge_row(r) for r in rows]


def create_knowledge(title: str, content: str, *, category: str = "methodology", source: str = "", tags: list[str] | None = None, status: str = "draft", author_id: str = "", approved_by: str = "") -> dict[str, Any]:
    now = _utc()
    kid = str(uuid.uuid4())
    tag_list = [str(t).strip() for t in (tags or []) if str(t).strip()][:12]
    with _db(commit=True) as conn:
        conn.execute(
            "INSERT INTO knowledge_items(id, category, title, content, source, tags_json, status, author_id, approved_by, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (kid, category.strip() or "methodology", title.strip(), content.strip(), source.strip(),
             json.dumps(tag_list, ensure_ascii=False), status, author_id, approved_by, now, now),
        )
        return _knowledge_row(conn.execute("SELECT * FROM knowledge_items WHERE id=?", (kid,)).fetchone())


def update_knowledge(kid: str, **fields: Any) -> dict[str, Any] | None:
    allowed = {"category", "title", "content", "source", "status", "approved_by"}
    updates, params = [], []
    for k, v in fields.items():
        if k in allowed and v is not None:
            updates.append(f"{k}=?")
            params.append(str(v).strip())
        elif k == "tags" and isinstance(v, list):
            updates.append("tags_json=?")
            params.append(json.dumps([str(t).strip() for t in v if str(t).strip()][:12], ensure_ascii=False))
    if not updates:
        return None
    updates.append("updated_at=?")
    params.extend([_utc(), kid])
    with _db(commit=True) as conn:
        conn.execute(f"UPDATE knowledge_items SET {', '.join(updates)} WHERE id=?", params)
        row = conn.execute("SELECT * FROM knowledge_items WHERE id=?", (kid,)).fetchone()
        return _knowledge_row(row) if row else None


def delete_knowledge(kid: str) -> bool:
    with _db(commit=True) as conn:
        return conn.execute("DELETE FROM knowledge_items WHERE id=?", (kid,)).rowcount > 0


def list_competitors() -> list[dict[str, Any]]:
    with _db() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM competitors ORDER BY updated_at DESC").fetchall()]


def upsert_competitor(name: str, **fields: Any) -> dict[str, Any]:
    clean = name.strip()
    now = _utc()
    vals = {k: str(fields.get(k) or "").strip() for k in ("category", "website", "positioning", "strengths", "weaknesses", "watch_points")}
    with _db(commit=True) as conn:
        existing = conn.execute("SELECT id FROM competitors WHERE name=?", (clean,)).fetchone()
        if existing:
            conn.execute(
                "UPDATE competitors SET category=?, website=?, positioning=?, strengths=?, weaknesses=?, watch_points=?, updated_at=? WHERE id=?",
                (vals["category"], vals["website"], vals["positioning"], vals["strengths"], vals["weaknesses"], vals["watch_points"], now, existing["id"]),
            )
            return dict(conn.execute("SELECT * FROM competitors WHERE id=?", (existing["id"],)).fetchone())
        cid = str(uuid.uuid4())
        conn.execute(
            "INSERT INTO competitors(id, name, category, website, positioning, strengths, weaknesses, watch_points, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (cid, clean, vals["category"], vals["website"], vals["positioning"], vals["strengths"], vals["weaknesses"], vals["watch_points"], now),
        )
        return dict(conn.execute("SELECT * FROM competitors WHERE id=?", (cid,)).fetchone())


def delete_competitor(cid: str) -> bool:
    with _db(commit=True) as conn:
        return conn.execute("DELETE FROM competitors WHERE id=?", (cid,)).rowcount > 0


# ---------------------------------------------------------------- Sources & Intel Pipeline


def _source_row(r: sqlite3.Row) -> dict[str, Any]:
    item = dict(r)
    item["enabled"] = bool(item.get("enabled", 1))
    item["keywords"] = _parse_json(item.pop("keywords_json", "[]"), [])
    return item


def list_sources() -> list[dict[str, Any]]:
    with _db() as conn:
        return [_source_row(r) for r in conn.execute("SELECT * FROM sources ORDER BY created_at DESC").fetchall()]


def create_source(name: str, url: str, *, kind: str = "rss", keywords: list[str] | None = None) -> dict[str, Any]:
    now = _utc()
    sid = str(uuid.uuid4())
    kws = [str(k).strip() for k in (keywords or []) if str(k).strip()][:20]
    with _db(commit=True) as conn:
        conn.execute(
            "INSERT INTO sources(id, name, kind, url, keywords_json, enabled, health, created_at) VALUES (?,?,?,?,?,1,'unknown',?)",
            (sid, name.strip(), kind.strip() or "rss", url.strip(), json.dumps(kws, ensure_ascii=False), now),
        )
        return _source_row(conn.execute("SELECT * FROM sources WHERE id=?", (sid,)).fetchone())


def update_source(sid: str, **fields: Any) -> dict[str, Any] | None:
    updates, params = [], []
    for k in ("name", "kind", "url", "health", "last_ok_at", "last_error"):
        if k in fields and fields[k] is not None:
            updates.append(f"{k}=?")
            params.append(str(fields[k]))
    if "enabled" in fields and fields["enabled"] is not None:
        updates.append("enabled=?")
        params.append(1 if fields["enabled"] else 0)
    if "keywords" in fields and isinstance(fields["keywords"], list):
        updates.append("keywords_json=?")
        params.append(json.dumps([str(x).strip() for x in fields["keywords"] if str(x).strip()], ensure_ascii=False))
    if not updates:
        return None
    params.append(sid)
    with _db(commit=True) as conn:
        conn.execute(f"UPDATE sources SET {', '.join(updates)} WHERE id=?", params)
        row = conn.execute("SELECT * FROM sources WHERE id=?", (sid,)).fetchone()
        return _source_row(row) if row else None


def delete_source(sid: str) -> bool:
    with _db(commit=True) as conn:
        return conn.execute("DELETE FROM sources WHERE id=?", (sid,)).rowcount > 0


def insert_intel_item(title: str, content: str, content_hash: str, *, source_id: str = "", source_name: str = "", url: str = "", published_at: str = "") -> dict[str, Any] | None:
    now = _utc()
    iid = str(uuid.uuid4())
    with _db(commit=True) as conn:
        if conn.execute("SELECT 1 FROM intel_items WHERE content_hash=?", (content_hash,)).fetchone():
            return None
        conn.execute(
            "INSERT INTO intel_items(id, source_id, source_name, title, url, content, content_hash, published_at, fetched_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (iid, source_id, source_name, title.strip(), url.strip(), content.strip(), content_hash, published_at, now),
        )
        return dict(conn.execute("SELECT * FROM intel_items WHERE id=?", (iid,)).fetchone())


def create_intel_insight(
    intel_id: str, *, relevance_score: int, severity: str, summary: str, so_what: str,
    actions: list[str], citations: list[dict], gate_status: str, gate_report: dict, review_status: str,
) -> dict[str, Any]:
    now = _utc()
    nid = str(uuid.uuid4())
    with _db(commit=True) as conn:
        conn.execute(
            "INSERT INTO intel_insights(id, intel_id, relevance_score, severity, summary, so_what, actions_json, citations_json, gate_status, gate_report_json, review_status, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (nid, intel_id, int(relevance_score), severity, summary, so_what,
             json.dumps(actions, ensure_ascii=False), json.dumps(citations, ensure_ascii=False),
             gate_status, json.dumps(gate_report, ensure_ascii=False), review_status, now),
        )
    return get_intel_insight(nid)  # type: ignore[return-value]


def _insight_row(r: sqlite3.Row) -> dict[str, Any]:
    item = dict(r)
    item["actions"] = _parse_json(item.pop("actions_json", "[]"), [])
    item["citations"] = _parse_json(item.pop("citations_json", "[]"), [])
    item["gate_report"] = _parse_json(item.pop("gate_report_json", "{}"), {})
    return item


def get_intel_insight(insight_id: str) -> dict[str, Any] | None:
    with _db() as conn:
        row = conn.execute(
            "SELECT ins.*, it.title AS item_title, it.url AS item_url, it.source_name AS source_name, it.fetched_at AS fetched_at "
            "FROM intel_insights ins JOIN intel_items it ON it.id = ins.intel_id WHERE ins.id=?",
            (insight_id,),
        ).fetchone()
        return _insight_row(row) if row else None


def list_intel_insights(*, review_status: str = "", severity: str = "", query: str = "", limit: int = 80) -> list[dict[str, Any]]:
    clauses, params = [], []
    if review_status.strip():
        clauses.append("ins.review_status = ?")
        params.append(review_status.strip())
    if severity.strip():
        clauses.append("ins.severity = ?")
        params.append(severity.strip())
    if query.strip():
        like = f"%{query.strip()}%"
        clauses.append("(it.title LIKE ? OR ins.summary LIKE ? OR ins.so_what LIKE ?)")
        params.extend([like, like, like])
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    params.append(max(1, min(200, limit)))
    with _db() as conn:
        rows = conn.execute(
            f"SELECT ins.*, it.title AS item_title, it.url AS item_url, it.source_name AS source_name, it.fetched_at AS fetched_at "
            f"FROM intel_insights ins JOIN intel_items it ON it.id = ins.intel_id {where} ORDER BY ins.created_at DESC LIMIT ?",
            params,
        ).fetchall()
        return [_insight_row(r) for r in rows]


def update_intel_review(insight_id: str, review_status: str) -> dict[str, Any] | None:
    if review_status not in {"published", "pending_review", "rejected"}:
        raise ValueError("无效的审核状态")
    with _db(commit=True) as conn:
        conn.execute("UPDATE intel_insights SET review_status=? WHERE id=?", (review_status, insight_id))
    return get_intel_insight(insight_id)


# ---------------------------------------------------------------- Schedules & Inbox (user-scoped!)


def list_schedules(user_id: str | None = None) -> list[dict[str, Any]]:
    with _db() as conn:
        if user_id:
            rows = conn.execute("SELECT * FROM schedules WHERE user_id=? ORDER BY created_at DESC", (user_id,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM schedules ORDER BY created_at DESC").fetchall()
        return [{**dict(r), "enabled": bool(r["enabled"])} for r in rows]


def get_schedule(schedule_id: str, user_id: str | None = None) -> dict[str, Any] | None:
    with _db() as conn:
        if user_id:
            row = conn.execute("SELECT * FROM schedules WHERE id=? AND user_id=?", (schedule_id, user_id)).fetchone()
        else:
            row = conn.execute("SELECT * FROM schedules WHERE id=?", (schedule_id,)).fetchone()
        return {**dict(row), "enabled": bool(row["enabled"])} if row else None


def create_schedule(
    user_id: str, title: str, prompt: str, *, job_type: str = "chat", provider: str = "auto",
    interval_minutes: int = 0, daily_time: str = "", enabled: bool = True, next_run_at: str = "",
) -> dict[str, Any]:
    now = _utc()
    sid = str(uuid.uuid4())
    with _db(commit=True) as conn:
        conn.execute(
            "INSERT INTO schedules(id, user_id, title, prompt, job_type, provider, interval_minutes, daily_time, enabled, next_run_at, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (sid, user_id, title.strip(), prompt.strip(), job_type.strip() or "chat", provider.strip() or "auto",
             max(0, int(interval_minutes or 0)), daily_time.strip(), 1 if enabled else 0, next_run_at, now, now),
        )
        return {**dict(conn.execute("SELECT * FROM schedules WHERE id=?", (sid,)).fetchone()), "enabled": enabled}


def update_schedule(schedule_id: str, user_id: str | None = None, **fields: Any) -> dict[str, Any] | None:
    allowed = {"title", "prompt", "job_type", "provider", "interval_minutes", "daily_time", "enabled", "last_run_at", "next_run_at", "last_status", "session_id"}
    updates, params = [], []
    for k, v in fields.items():
        if k in allowed and v is not None:
            updates.append(f"{k}=?")
            params.append((1 if v else 0) if k == "enabled" else v)
    if not updates:
        return get_schedule(schedule_id, user_id)
    updates.append("updated_at=?")
    params.append(_utc())
    where = "WHERE id=? AND user_id=?" if user_id else "WHERE id=?"
    params.extend([schedule_id, user_id] if user_id else [schedule_id])
    with _db(commit=True) as conn:
        conn.execute(f"UPDATE schedules SET {', '.join(updates)} {where}", params)
    return get_schedule(schedule_id, user_id)


def delete_schedule(user_id: str, schedule_id: str) -> bool:
    with _db(commit=True) as conn:
        return conn.execute("DELETE FROM schedules WHERE id=? AND user_id=?", (schedule_id, user_id)).rowcount > 0


def list_inbox(user_id: str, limit: int = 80) -> list[dict[str, Any]]:
    with _db() as conn:
        rows = conn.execute("SELECT * FROM inbox_items WHERE user_id=? ORDER BY created_at DESC LIMIT ?", (user_id, max(1, min(200, limit)))).fetchall()
        return [{**dict(r), "unread": bool(r["unread"]), "citations": _parse_json(r["citations_json"], [])} for r in rows]


def create_inbox_item(user_id: str, title: str, content: str, *, kind: str = "report", summary: str = "", schedule_id: str = "", session_id: str = "", citations: list[dict] | None = None) -> dict[str, Any]:
    now = _utc()
    iid = str(uuid.uuid4())
    short = summary.strip() or content.strip().replace("\n", " ")[:180]
    cits = [c for c in (citations or []) if isinstance(c, dict)]
    with _db(commit=True) as conn:
        conn.execute(
            "INSERT INTO inbox_items(id, user_id, kind, schedule_id, session_id, title, summary, content, citations_json, unread, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,1,?)",
            (iid, user_id, kind, schedule_id, session_id, title.strip(), short, content, json.dumps(cits, ensure_ascii=False), now),
        )
        row = conn.execute("SELECT * FROM inbox_items WHERE id=?", (iid,)).fetchone()
        return {**dict(row), "unread": True, "citations": cits}


def mark_inbox_read(user_id: str, item_id: str, unread: bool = False) -> bool:
    with _db(commit=True) as conn:
        return conn.execute("UPDATE inbox_items SET unread=? WHERE id=? AND user_id=?", (1 if unread else 0, item_id, user_id)).rowcount > 0


def delete_inbox_item(user_id: str, item_id: str) -> bool:
    with _db(commit=True) as conn:
        return conn.execute("DELETE FROM inbox_items WHERE id=? AND user_id=?", (item_id, user_id)).rowcount > 0
