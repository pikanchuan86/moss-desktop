"""本机控制桥:接近 Codex 的终端/文件/打开能力(macOS)。"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import tempfile
from pathlib import Path

from settings import MOSS_HOME

HOME = Path.home()
WORKSPACE_DEFAULT = HOME


class ControlError(RuntimeError):
    pass


_BLOCK_PATTERNS = [
    r"\brm\s+-rf\s+/\b",
    r"\bmkfs\b",
    r"\bdd\s+if=",
    r"\bdiskutil\s+(erase|partition)",
    r":\(\)\s*\{\s*:\|:\s*&\s*\}\s*;",
    r"\bshutdown\b",
    r"\breboot\b",
    r"\bsudo\s+rm\b",
    r">\s*/dev/sd",
    r"\bcurl\b.+\|\s*(ba)?sh\b",
    r"\bwget\b.+\|\s*(ba)?sh\b",
]


def _blocked(command: str) -> str | None:
    text = command.strip()
    for pat in _BLOCK_PATTERNS:
        if re.search(pat, text, re.I):
            return f"拒绝执行高风险命令(匹配安全规则): {pat}"
    return None


def _resolve_path(path: str, *, must_exist: bool = False) -> Path:
    raw = (path or "").strip()
    if not raw:
        raise ControlError("path 不能为空")
    p = Path(raw).expanduser()
    if not p.is_absolute():
        p = (WORKSPACE_DEFAULT / p).resolve()
    else:
        p = p.resolve()
    # 默认限制在用户家目录与 /tmp，避免误伤系统
    allowed_roots = [HOME.resolve(), Path("/tmp").resolve(), Path(tempfile.gettempdir()).resolve(), MOSS_HOME.resolve()]
    if not any(str(p).startswith(str(root) + os.sep) or p == root for root in allowed_roots):
        raise ControlError(f"路径超出允许范围(仅限家目录与临时目录): {p}")
    if must_exist and not p.exists():
        raise ControlError(f"路径不存在: {p}")
    return p


CONTROL_TOOLS = [
    {
        "name": "shell",
        "description": (
            "在主人的 Mac 上执行 shell 命令(类 Codex 终端)。"
            "用于打开程序、跑脚本、git、包管理、系统查询等。"
            "返回 stdout/stderr/exit_code。危险破坏性命令会被拒绝。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "要执行的命令"},
                "cwd": {"type": "string", "description": "工作目录,默认家目录"},
                "timeout_sec": {"type": "integer", "default": 60},
            },
            "required": ["command"],
        },
    },
    {
        "name": "open_url",
        "description": "用系统默认浏览器打开网址(macOS open)。",
        "parameters": {
            "type": "object",
            "properties": {"url": {"type": "string"}},
            "required": ["url"],
        },
    },
    {
        "name": "open_path",
        "description": "用系统默认应用打开本地文件/文件夹/App(macOS open)。",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "app": {"type": "string", "description": "可选,指定 App 名,如 Safari"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "list_dir",
        "description": "列出目录内容。",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "default": "~"},
                "limit": {"type": "integer", "default": 80},
            },
        },
    },
    {
        "name": "read_file",
        "description": "读取文本文件内容(截断)。",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "max_chars": {"type": "integer", "default": 12000},
            },
            "required": ["path"],
        },
    },
    {
        "name": "write_file",
        "description": "写入文本文件(覆盖或创建)。用于改配置、写脚本、生成笔记。",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "content": {"type": "string"},
                "mkdir": {"type": "boolean", "default": True},
            },
            "required": ["path", "content"],
        },
    },
    {
        "name": "screenshot",
        "description": "截取当前屏幕到文件,返回图片路径。用于观察桌面状态后再操作。",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "可选保存路径,默认 ~/.moss/screenshots/最新.png",
                }
            },
        },
    },
]


async def shell(command: str, cwd: str | None = None, timeout_sec: int = 60) -> str:
    cmd = (command or "").strip()
    if not cmd:
        raise ControlError("command 不能为空")
    reason = _blocked(cmd)
    if reason:
        raise ControlError(reason)
    workdir = _resolve_path(cwd or str(HOME), must_exist=True)
    timeout = max(5, min(180, int(timeout_sec or 60)))
    proc = await asyncio.create_subprocess_shell(
        cmd,
        cwd=str(workdir),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env={**os.environ, "LANG": os.environ.get("LANG", "en_US.UTF-8")},
    )
    try:
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        with contextlib.suppress(Exception):
            proc.kill()
        raise ControlError(f"命令超时({timeout}s): {cmd[:120]}")
    stdout = (stdout_b or b"").decode("utf-8", "replace")
    stderr = (stderr_b or b"").decode("utf-8", "replace")
    out = [
        f"exit_code: {proc.returncode}",
        f"cwd: {workdir}",
        "--- stdout ---",
        stdout[-12000:] if stdout else "(empty)",
    ]
    if stderr.strip():
        out.extend(["--- stderr ---", stderr[-6000:]])
    return "\n".join(out)


async def open_url(url: str) -> str:
    u = (url or "").strip()
    if not re.match(r"^https?://", u, re.I):
        raise ControlError("url 必须以 http(s):// 开头")
    proc = await asyncio.create_subprocess_exec(
        "open",
        u,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    _, err = await proc.communicate()
    if proc.returncode != 0:
        raise ControlError((err or b"").decode("utf-8", "replace")[:300] or "open 失败")
    return f"已打开: {u}"


async def open_path(path: str, app: str | None = None) -> str:
    p = _resolve_path(path, must_exist=True)
    args = ["open"]
    if app:
        args.extend(["-a", app.strip()])
    args.append(str(p))
    proc = await asyncio.create_subprocess_exec(
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    _, err = await proc.communicate()
    if proc.returncode != 0:
        raise ControlError((err or b"").decode("utf-8", "replace")[:300] or "open 失败")
    return f"已打开: {p}" + (f" (via {app})" if app else "")


async def list_dir(path: str = "~", limit: int = 80) -> str:
    p = _resolve_path(path or "~", must_exist=True)
    if not p.is_dir():
        raise ControlError(f"不是目录: {p}")
    entries = sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))
    lim = max(1, min(200, int(limit or 80)))
    lines = [f"{p} ({len(entries)} items, showing {min(lim, len(entries))})"]
    for item in entries[:lim]:
        kind = "dir" if item.is_dir() else "file"
        try:
            size = item.stat().st_size if item.is_file() else "-"
        except Exception:
            size = "?"
        lines.append(f"- [{kind}] {item.name}\t{size}")
    if len(entries) > lim:
        lines.append(f"... {len(entries) - lim} more")
    return "\n".join(lines)


async def read_file(path: str, max_chars: int = 12000) -> str:
    p = _resolve_path(path, must_exist=True)
    if not p.is_file():
        raise ControlError(f"不是文件: {p}")
    if p.stat().st_size > 2_000_000:
        raise ControlError("文件过大(>2MB),请换更小文件或用 shell 处理")
    text = p.read_text(encoding="utf-8", errors="replace")
    limit = max(500, min(50000, int(max_chars or 12000)))
    if len(text) > limit:
        return text[:limit] + f"\n\n...[truncated {len(text) - limit} chars]"
    return text


async def write_file(path: str, content: str, mkdir: bool = True) -> str:
    p = _resolve_path(path, must_exist=False)
    if p.suffix.lower() in {".zshrc", ".bashrc", ".zprofile", ".bash_profile"} and "MOSS_ALLOW_DOTFILE" not in os.environ:
        # 仍允许写,但明确提示
        pass
    if mkdir:
        p.parent.mkdir(parents=True, exist_ok=True)
    data = content if isinstance(content, str) else str(content)
    p.write_text(data, encoding="utf-8")
    return f"已写入 {p} ({len(data)} chars)"


async def screenshot(path: str | None = None) -> str:
    if path:
        out = _resolve_path(path, must_exist=False)
    else:
        out = MOSS_HOME / "screenshots" / "latest.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    proc = await asyncio.create_subprocess_exec(
        "screencapture",
        "-x",
        str(out),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    _, err = await proc.communicate()
    if proc.returncode != 0 or not out.exists():
        raise ControlError(
            ((err or b"").decode("utf-8", "replace")[:300])
            or "截屏失败。请在系统设置→隐私与安全性→屏幕录制中允许莫丝。"
        )
    return f"截屏已保存: {out} ({out.stat().st_size} bytes)"


def control_dispatch():
    return {
        "shell": lambda a: shell(a.get("command", ""), a.get("cwd"), a.get("timeout_sec", 60)),
        "open_url": lambda a: open_url(a.get("url", "")),
        "open_path": lambda a: open_path(a.get("path", ""), a.get("app")),
        "list_dir": lambda a: list_dir(a.get("path", "~"), a.get("limit", 80)),
        "read_file": lambda a: read_file(a.get("path", ""), a.get("max_chars", 12000)),
        "write_file": lambda a: write_file(a.get("path", ""), a.get("content", ""), a.get("mkdir", True)),
        "screenshot": lambda a: screenshot(a.get("path")),
    }
