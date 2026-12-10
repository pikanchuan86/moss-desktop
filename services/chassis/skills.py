"""丁元英营销技能库（SKILL.md 自动发现与 /斜杠命令解析）。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import settings


def _parse_skill(path: Path, source: str) -> dict[str, Any] | None:
    try:
        raw = path.read_text(encoding="utf-8", errors="replace").strip()
    except Exception:
        return None
    if not raw:
        return None
    name = path.parent.name
    desc = ""
    body = raw
    if raw.startswith("---"):
        parts = raw.split("---", 2)
        if len(parts) == 3:
            front, body = parts[1], parts[2].strip()
            if m := re.search(r"^name:\s*(.+)$", front, re.M):
                name = m.group(1).strip().strip("\"'")
            if m := re.search(r"^description:\s*(.+)$", front, re.M):
                desc = m.group(1).strip().strip("\"'")
    if not desc:
        desc = next((ln.strip("# ").strip() for ln in body.splitlines() if ln.strip()), "")[:120]
    return {"name": name, "description": desc, "source": source, "content": body[:16000]}


def discover_skills() -> list[dict[str, Any]]:
    roots = (
        (settings.DING_HOME / "skills", "custom"),
        (settings.REPO_ROOT / "assets" / "dingyuanying" / "skills", "builtin"),
    )
    seen: dict[str, dict[str, Any]] = {}
    for root, source in roots:
        if not root.is_dir():
            continue
        for entry in sorted(root.iterdir()):
            sf = entry / "SKILL.md" if entry.is_dir() else None
            if sf and sf.is_file():
                parsed = _parse_skill(sf, source)
                if parsed and parsed["name"] not in seen:
                    seen[parsed["name"]] = parsed
    return list(seen.values())


def resolve_slash_skill(user_text: str) -> tuple[dict[str, Any] | None, str]:
    m = re.match(r"^/([^\s]+)(?:\s+([\s\S]*))?$", (user_text or "").strip())
    if not m:
        return None, user_text
    target = m.group(1).lower()
    rest = (m.group(2) or "").strip()
    for skill in discover_skills():
        if skill["name"].lower() == target:
            return skill, rest or f"执行营销技能 /{skill['name']}"
    return None, user_text
