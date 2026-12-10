"""按 user_id 严格隔离的记忆召回、自动偏好提炼与长会话上下文压缩。"""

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
    for chunk in re.findall(r"[\u4e00-\u9fff]+", lower):
        if len(chunk) == 1:
            words.add(chunk)
        else:
            for i in range(len(chunk) - 1):
                words.add(chunk[i : i + 2])
    return words


def relevant_memories(user_id: str, query: str, *, limit: int = 20) -> list[dict[str, Any]]:
    """只召回当前 user_id 命名空间内的记忆，按相关性 + 新近度排序。"""
    items = list_memory(user_id, limit=200)
    if not items:
        return []
    q_tokens = _tokens(query)
    if not q_tokens:
        return items[:limit]
    scored = []
    for idx, item in enumerate(items):
        overlap = len(q_tokens & _tokens(item.get("content") or ""))
        recency = max(0.0, 1.5 - idx * 0.03)
        kind_bonus = 0.6 if item.get("kind") == "preference" else 0.0
        scored.append((overlap * 2.0 + recency + kind_bonus, item))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [item for _, item in scored[:limit]]


def maybe_distill_memory(user_id: str, user_text: str) -> dict[str, Any] | None:
    cleaned = (user_text or "").strip()
    if not cleaned or len(cleaned) > 180 or "\n" in cleaned:
        return None
    for kind, pattern in _AUTO_PATTERNS:
        if m := pattern.match(cleaned):
            fact = m.group(1).strip(" 。.;；")
            if len(fact) >= 4:
                return upsert_memory(user_id, fact, kind=kind)
    return None


def compact_session_summary(user_id: str, session_id: str, *, keep_recent: int = 14) -> str:
    history = list_messages(user_id, session_id, limit=200)
    if len(history) <= keep_recent + 6:
        return ""
    points = []
    for item in history[:-keep_recent]:
        text = str(item.get("content") or "").strip().replace("\n", " ")
        if not text:
            continue
        label = "用户" if item.get("role") == "user" else "特劳特"
        points.append(f"- {label}: {text[:140]}")
    summary = "\n".join(points[-18:])[:2400]
    if summary:
        update_session(user_id, session_id, summary=summary)
    return summary
