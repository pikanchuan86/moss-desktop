"""本地 Skills (SKILL.md) 发现、工作区文件树/Git Diff 视图与 MCP 配置。"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from config_store import load_config, save_config
from desktop_control import ControlError, _resolve_path
from process_control import run_process
from settings import MOSS_HOME

_SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", "release", ".next", ".cache"}


def _parse_skill_file(path: Path, source: str) -> dict[str, Any] | None:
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
        first = next((ln.strip("# ").strip() for ln in body.splitlines() if ln.strip()), "")
        desc = first[:120]
    return {"name": name, "description": desc, "path": str(path), "source": source, "content": body[:16000]}


def discover_skills(working_dir: str = "") -> list[dict[str, Any]]:
    roots: list[tuple[Path, str]] = [
        (MOSS_HOME / "skills", "moss"),
        (Path.home() / ".agents" / "skills", "agents"),
    ]
    if working_dir:
        wd = Path(working_dir).expanduser()
        roots.insert(0, (wd / ".moss" / "skills", "workspace"))
        roots.insert(1, (wd / ".claude" / "skills", "workspace"))
    seen: dict[str, dict[str, Any]] = {}
    for root, source in roots:
        if not root.is_dir():
            continue
        for entry in sorted(root.iterdir()):
            skill_file = entry / "SKILL.md" if entry.is_dir() else (entry if entry.name == "SKILL.md" else None)
            if skill_file and skill_file.is_file():
                parsed = _parse_skill_file(skill_file, source)
                if parsed and parsed["name"] not in seen:
                    seen[parsed["name"]] = parsed
    return list(seen.values())


def resolve_slash_skill(user_text: str, working_dir: str = "") -> tuple[dict[str, Any] | None, str]:
    """检测消息是否以 /skill-name 开头；命中时返回 (skill, 剩余指令)。"""
    m = re.match(r"^/([A-Za-z0-9._-]+)(?:\s+([\s\S]*))?$", (user_text or "").strip())
    if not m:
        return None, user_text
    target = m.group(1).lower()
    rest = (m.group(2) or "").strip()
    for skill in discover_skills(working_dir):
        if skill["name"].lower() == target:
            return skill, rest or f"执行技能 {skill['name']}"
    return None, user_text


def workspace_tree(path: str, *, max_depth: int = 3, max_entries: int = 200) -> dict[str, Any]:
    root = _resolve_path(path, must_exist=True)
    if not root.is_dir():
        raise ControlError(f"不是目录: {root}")
    entries: list[dict[str, Any]] = []

    def walk(cur: Path, depth: int) -> None:
        if depth > max_depth or len(entries) >= max_entries:
            return
        try:
            children = sorted(cur.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))
        except Exception:
            return
        for child in children:
            if len(entries) >= max_entries:
                return
            if child.name in _SKIP_DIRS or child.name.startswith(".DS_Store"):
                continue
            rel = str(child.relative_to(root))
            is_dir = child.is_dir()
            entries.append({"path": str(child), "rel": rel, "name": child.name, "kind": "dir" if is_dir else "file", "depth": depth})
            if is_dir and depth < max_depth:
                walk(child, depth + 1)

    walk(root, 0)
    return {"root": str(root), "entries": entries, "truncated": len(entries) >= max_entries}


def workspace_read_file(path: str, *, max_chars: int = 40000) -> dict[str, Any]:
    p = _resolve_path(path, must_exist=True)
    if p in {(MOSS_HOME / "token").resolve(), (MOSS_HOME / ".env").resolve(), (MOSS_HOME / "config.json").resolve()}:
        raise ControlError("敏感凭证文件不可在工作区预览")
    if not p.is_file():
        raise ControlError(f"不是文件: {p}")
    size = p.stat().st_size
    if size > 1_000_000:
        raise ControlError("文件过大(>1MB)，暂不支持直接预览")
    text = p.read_bytes().decode("utf-8", "replace")
    return {"path": str(p), "size": size, "truncated": len(text) > max_chars, "content": text[:max_chars]}


async def workspace_git_diff(path: str) -> dict[str, Any]:
    root = _resolve_path(path, must_exist=True)
    code, top_b, _ = await run_process("git", "-C", str(root), "rev-parse", "--show-toplevel", timeout=8)
    if code != 0:
        return {"isGit": False, "branch": "", "status": [], "diff": ""}
    _, branch_b, _ = await run_process("git", "-C", str(root), "rev-parse", "--abbrev-ref", "HEAD", timeout=8)
    _, st_b, _ = await run_process("git", "-C", str(root), "status", "--short", timeout=8)
    _, diff_b, _ = await run_process("git", "-C", str(root), "diff", "--no-color", timeout=10)
    status_lines = [ln for ln in (st_b or b"").decode("utf-8", "replace").splitlines() if ln.strip()]
    return {
        "isGit": True,
        "repoRoot": (top_b or b"").decode("utf-8", "replace").strip(),
        "branch": (branch_b or b"").decode("utf-8", "replace").strip(),
        "status": status_lines[:120],
        "diff": (diff_b or b"").decode("utf-8", "replace")[:40000],
    }


def workspace_context_summary(working_dir: str) -> str:
    if not working_dir:
        return ""
    try:
        root = _resolve_path(working_dir, must_exist=True)
        if not root.is_dir():
            return ""
        items = [e.name + ("/" if e.is_dir() else "") for e in sorted(root.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower())) if e.name not in _SKIP_DIRS][:30]
        return f"当前工作目录：{root}\n顶层条目：{', '.join(items) if items else '(空目录)'}"
    except Exception:
        return ""


def list_mcp_servers() -> dict[str, Any]:
    return dict(load_config().get("mcpServers") or {})


def upsert_mcp_server(name: str, spec: dict[str, Any]) -> dict[str, Any]:
    key = re.sub(r"[^A-Za-z0-9_-]", "", (name or "").strip())
    if not key:
        raise ValueError("MCP 名称仅支持字母、数字、下划线和短横线")
    cmd = str(spec.get("command") or "").strip()
    if not cmd:
        raise ValueError("MCP command 不能为空")
    args = [str(a) for a in (spec.get("args") or []) if str(a).strip()]
    env = {str(k): str(v) for k, v in (spec.get("env") or {}).items() if str(k).strip()}
    servers = list_mcp_servers()
    servers[key] = {"command": cmd, "args": args, "env": env, "enabled": bool(spec.get("enabled", True))}
    save_config({"mcpServers": servers})
    return servers


def delete_mcp_server(name: str) -> dict[str, Any]:
    servers = list_mcp_servers()
    servers.pop(name, None)
    save_config({"mcpServers": servers})
    return servers
