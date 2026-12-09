"""智能记忆召回、自动偏好提炼与长会话上下文压缩。"""

from __future__ import annotations

import re
from typing import Any

from store import list_memory, list_messages, update_session, upsert_memory

_AUTO_PATTERNS = (
    ("preference", re.compile(r"^(?:请)?(?:记住|记一下|以后都|从现在起|我习惯|我偏好|不要给我|别给我)[：:，,\s]*(.{4,160})$")),
)


def _tokens(text: str) -> set[str]:
    lower = (text or "").lower()
    words = set(re.findall(r"[a-z0-9_./-]{2,}", lower))
    cjk = re.findall(r"[\u4e00-\u9fff]+", lower)
    for chunk in cjk:
        if len(chunk) == 1:
            words.add(chunk)
        else:
            for i in range(len(chunk) - 1):
                words.add(chunk[i : i + 2])
    return words


def relevant_memories(query: str, *, limit: int = 24) -> list[dict[str, Any]]:
    """按查询相关性 + 新近度混合排序召回记忆。"""
    all_items = list_memory(limit=200)
    if not all_items:
        return []
    q_tokens = _tokens(query)
    if not q_tokens:
        return all_items[:limit]
    scored = []
    for idx, item in enumerate(all_items):
        m_tokens = _tokens(item.get("content") or "")
        overlap = len(q_tokens & m_tokens)
        recency_bonus = max(0.0, 1.5 - idx * 0.03)
        kind_bonus = 0.6 if item.get("kind") == "preference" else 0.0
        scored.append((overlap * 2.0 + recency_bonus + kind_bonus, item))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [item for _, item in scored[:limit]]


def maybe_distill_memory(user_text: str) -> dict[str, Any] | None:
    """识别用户显式交代的长期偏好/规则并写入记忆（去重）。"""
    cleaned = (user_text or "").strip()
    if not cleaned or len(cleaned) > 180 or "\n" in cleaned:
        return None
    for kind, pattern in _AUTO_PATTERNS:
        if m := pattern.match(cleaned):
            fact = m.group(1).strip(" 。.;；")
            if len(fact) >= 4:
                return upsert_memory(fact, kind=kind)
    return None


def compact_session_summary(session_id: str, *, keep_recent: int = 16) -> str:
    """对话超过阈值时，把早期轮次压缩成结构化摘要存入 sessions.summary。"""
    history = list_messages(session_id, limit=200)
    if len(history) <= keep_recent + 6:
        return ""
    older = history[:-keep_recent]
    points = []
    for item in older:
        role = item.get("role")
        text = str(item.get("content") or "").strip().replace("\n", " ")
        if not text:
            continue
        label = "主人" if role == "user" else "莫丝"
        tools = [t.get("name") for t in (item.get("tools") or []) if t.get("name")]
        tool_note = f" [工具:{','.join(tools[:4])}]" if tools else ""
        points.append(f"- {label}: {text[:140]}{tool_note}")
    summary = "\n".join(points[-18:])[:2400]
    if summary:
        update_session(session_id, summary=summary)
    return summary
