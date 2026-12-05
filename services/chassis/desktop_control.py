"""本机控制桥:接近 Codex 的终端/文件/打开能力(macOS)。"""

from __future__ import annotations

import asyncio
import difflib
import hashlib
import os
import re
import stat
import tempfile
from pathlib import Path

from process_control import run_process
from run_control import current_run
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
            "返回 stdout/stderr/exit_code。每次命令须在桌面确认后执行，危险破坏性命令会被拒绝。"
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
        "description": "创建或修改文本文件。覆盖前必须在本次任务中完整read_file，且原文件未改变；重要配置须在桌面确认差异。用户拒绝后不得换shell绕过。",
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
    # 任意 shell 能绕过文件工具的限制，因此确认的是将执行的完整命令。
    await current_run().approve("shell", "运行本机命令", f"工作目录：{workdir}\n\n{cmd}")
    child_env = {key: value for key, value in os.environ.items() if key != "MOSS_TOKEN"}
    child_env["LANG"] = os.environ.get("LANG", "en_US.UTF-8")
    try:
        code, stdout_b, stderr_b = await run_process(
            "/bin/sh", "-c", cmd, cwd=str(workdir), env=child_env, timeout=timeout,
        )
    except asyncio.TimeoutError:
        raise ControlError(f"命令超时({timeout}s)，进程已回收: {cmd[:120]}")
    stdout = (stdout_b or b"").decode("utf-8", "replace")
    stderr = (stderr_b or b"").decode("utf-8", "replace")
    out = [
        f"exit_code: {code}",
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
    code, _, err = await run_process("open", u)
    if code != 0:
        raise ControlError((err or b"").decode("utf-8", "replace")[:300] or "open 失败")
    return f"已打开: {u}"


async def open_path(path: str, app: str | None = None) -> str:
    p = _resolve_path(path, must_exist=True)
    args = ["open"]
    if app:
        args.extend(["-a", app.strip()])
    args.append(str(p))
    code, _, err = await run_process(*args)
    if code != 0:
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


def _private_path(p: Path) -> bool:
    return p == (MOSS_HOME / "token").resolve() or p == (MOSS_HOME / ".env").resolve()


def _protected_path(p: Path) -> bool:
    names = {".zshrc", ".bashrc", ".zprofile", ".bash_profile", ".profile", ".zshenv"}
    parts = set(p.parts)
    return (p.name in names or p.name == ".env" or p.name.startswith(".env.")
            or bool(parts & {".ssh", ".codex", ".claude", ".hermes", ".git"})
            or "LaunchAgents" in parts or "LaunchDaemons" in parts)


async def read_file(path: str, max_chars: int = 12000) -> str:
    p = _resolve_path(path, must_exist=True)
    if _private_path(p):
        raise ControlError("运行凭证不能通过模型文件工具读取。")
    if not p.is_file():
        raise ControlError(f"不是文件: {p}")
    if p.stat().st_size > 2_000_000:
        raise ControlError("文件过大(>2MB),请换更小文件")
    raw = p.read_bytes()
    text = raw.decode("utf-8", "replace")
    control = current_run()
    limit = max(500, min(50000, int(max_chars or 12000)))
    if len(text) > limit:
        control.reads.pop(p, None)
        return text[:limit] + f"\n\n...[truncated {len(text) - limit} chars；尚未完整读取，不能覆盖]"
    control.reads[p] = hashlib.sha256(raw).hexdigest()
    return text


async def write_file(path: str, content: str, mkdir: bool = True) -> str:
    p = _resolve_path(path, must_exist=False)
    if _private_path(p):
        raise ControlError("运行凭证不能通过模型文件工具修改。")
    control = current_run()
    data = content if isinstance(content, str) else str(content)
    encoded = data.encode("utf-8")
    existed = p.exists()
    before = p.read_bytes() if existed and p.is_file() else None
    if existed:
        if before is None:
            raise ControlError(f"不是文件: {p}")
        expected = control.reads.get(p)
        if expected is None:
            raise ControlError("覆盖前必须在本次任务中用 read_file 完整读取此文件。")
        if hashlib.sha256(before).hexdigest() != expected:
            raise ControlError("文件在读取后已改变，请重新读取并根据新内容修改。")
    if _protected_path(p):
        diff = "".join(difflib.unified_diff(
            (before or b"").decode("utf-8", "replace").splitlines(keepends=True),
            data.splitlines(keepends=True), fromfile=str(p), tofile=str(p),
        ))
        if len(diff) > 30000:
            raise ControlError("配置修改过大，无法完整展示差异；请缩小本次修改。")
        await control.approve("protected_file", "修改重要配置", diff or str(p))
    # 审批期间用户可能修改目标；写入前重新确认内容和路径。
    if _resolve_path(path) != p or p.exists() != existed:
        raise ControlError("目标路径已改变，请重新读取。")
    if existed and p.read_bytes() != before:
        raise ControlError("文件在确认期间已改变，请重新读取。")
    if mkdir:
        p.parent.mkdir(parents=True, exist_ok=True)
    if not existed:
        with p.open("xb") as target:
            target.write(encoded)
    else:
        mode = stat.S_IMODE(p.stat().st_mode)
        fd, temp_path = tempfile.mkstemp(prefix=f".{p.name}.moss-", dir=p.parent)
        try:
            with os.fdopen(fd, "wb") as target:
                target.write(encoded)
                target.flush()
                os.fsync(target.fileno())
                os.fchmod(target.fileno(), mode)
            os.replace(temp_path, p)
        finally:
            if os.path.exists(temp_path):
                os.unlink(temp_path)
    control.reads.pop(p, None)
    return f"已写入 {p} ({len(data)} chars)"


async def screenshot(path: str | None = None) -> str:
    if path:
        out = _resolve_path(path, must_exist=False)
    else:
        out = MOSS_HOME / "screenshots" / "latest.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    code, _, err = await run_process("screencapture", "-x", str(out))
    if code != 0 or not out.exists():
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
