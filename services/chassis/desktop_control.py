"""本机控制桥:终端/文件精准编辑/代码检索/截屏与分级权限(macOS)。"""

from __future__ import annotations

import asyncio
import difflib
import fnmatch
import hashlib
import os
import re
import shlex
import stat
import tempfile
from pathlib import Path

from process_control import run_process
from run_control import current_run
from settings import MOSS_HOME

HOME = Path.home()
WORKSPACE_DEFAULT = HOME

_SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", "release"}


class ControlError(RuntimeError):
    pass


_BLOCK_PATTERNS = (
    r"\brm\s+-rf\s+/\b", r"\bmkfs\b", r"\bdd\s+if=", r"\bdiskutil\s+(erase|partition)",
    r":\(\)\s*\{\s*:\|:\s*&\s*\}\s*;", r"\bshutdown\b", r"\breboot\b", r"\bsudo\s+rm\b",
    r">\s*/dev/sd", r"\bcurl\b.+\|\s*(ba)?sh\b", r"\bwget\b.+\|\s*(ba)?sh\b",
)

_READONLY_CMDS = {"ls", "pwd", "cat", "head", "tail", "wc", "which", "file", "stat", "uname", "date", "whoami", "rg", "grep", "find", "du", "df", "ps", "env"}
_READONLY_GIT = {"status", "diff", "log", "branch", "show", "rev-parse", "ls-files", "remote"}
_SHELL_META = re.compile(r"[;&|><`$]|\n")


def _is_safe_readonly_shell(cmd: str) -> bool:
    if _SHELL_META.search(cmd):
        return False
    try:
        parts = shlex.split(cmd)
    except ValueError:
        return False
    if not parts:
        return False
    head = Path(parts[0]).name
    if head in _READONLY_CMDS:
        return not (head == "find" and any(a in {"-exec", "-execdir", "-delete", "-ok"} for a in parts[1:]))
    if head == "git":
        sub = next((a for a in parts[1:] if not a.startswith("-") and a != "-C"), "")
        # skip path arg right after -C
        idx = 1
        while idx < len(parts):
            if parts[idx] == "-C":
                idx += 2
            elif parts[idx].startswith("-"):
                idx += 1
            else:
                sub = parts[idx]
                break
        return sub in _READONLY_GIT
    if head in {"python", "python3", "node", "npm", "git"} and parts[1:] in (["--version"], ["-v"], ["-V"]):
        return True
    return False


def _blocked(command: str) -> str | None:
    text = command.strip()
    for pat in _BLOCK_PATTERNS:
        if re.search(pat, text, re.I):
            return f"拒绝执行高风险命令(匹配安全规则): {pat}"
    return None


def _active_workdir() -> Path:
    try:
        wd = current_run().working_dir
        if wd and wd.exists():
            return wd
    except Exception:
        pass
    return WORKSPACE_DEFAULT


def _resolve_path(path: str, *, must_exist: bool = False) -> Path:
    raw = (path or "").strip()
    if not raw:
        raise ControlError("path 不能为空")
    p = Path(raw).expanduser()
    p = (p if p.is_absolute() else _active_workdir() / p).resolve()
    allowed = (HOME.resolve(), Path("/tmp").resolve(), Path(tempfile.gettempdir()).resolve(), MOSS_HOME.resolve())
    if not any(str(p).startswith(str(root) + os.sep) or p == root for root in allowed):
        raise ControlError(f"路径超出允许范围(仅限家目录与临时目录): {p}")
    if must_exist and not p.exists():
        raise ControlError(f"路径不存在: {p}")
    return p


def _spec(name: str, description: str, properties: dict, required: list[str] | None = None) -> dict:
    params: dict = {"type": "object", "properties": properties}
    if required:
        params["required"] = required
    return {"name": name, "description": description, "parameters": params}


CONTROL_TOOLS = [
    _spec(
        "shell",
        "在主人的 Mac 上执行 shell 命令(类 Codex 终端)。用于跑脚本、git、构建测试、系统查询等。"
        "平衡模式下只读命令自动放行，修改类命令须确认；危险破坏性命令会被拒绝。",
        {"command": {"type": "string", "description": "要执行的命令"}, "cwd": {"type": "string", "description": "工作目录,默认当前任务目录"}, "timeout_sec": {"type": "integer", "default": 60}},
        ["command"],
    ),
    _spec("open_url", "用系统默认浏览器打开网址(macOS open)。", {"url": {"type": "string"}}, ["url"]),
    _spec("open_path", "用系统默认应用打开本地文件/文件夹/App(macOS open)。", {"path": {"type": "string"}, "app": {"type": "string", "description": "可选,指定 App 名,如 Safari"}}, ["path"]),
    _spec("list_dir", "列出目录内容。", {"path": {"type": "string", "default": "."}, "limit": {"type": "integer", "default": 80}}),
    _spec("find_files", "按通配符递归查找工作目录中的文件(自动忽略 .git/node_modules/.venv)。", {"pattern": {"type": "string", "default": "*"}, "path": {"type": "string", "default": "."}, "limit": {"type": "integer", "default": 80}}),
    _spec("grep_files", "在目录内搜索文本或正则表达式，返回 文件:行号 与匹配片段。", {"query": {"type": "string", "description": "关键词或正则"}, "path": {"type": "string", "default": "."}, "glob": {"type": "string", "description": "可选文件名过滤,如 *.py"}, "max_results": {"type": "integer", "default": 50}}, ["query"]),
    _spec("read_file", "读取文本文件内容(截断)。", {"path": {"type": "string"}, "max_chars": {"type": "integer", "default": 24000}}, ["path"]),
    _spec(
        "edit_file",
        "精准局部修改已有文本文件（推荐优先于整文件重写）。修改前必须在本次任务完整 read_file。",
        {"path": {"type": "string"}, "old_text": {"type": "string", "description": "要替换的原文本片段"}, "new_text": {"type": "string", "description": "替换后的新文本"}, "replace_all": {"type": "boolean", "default": False}},
        ["path", "old_text", "new_text"],
    ),
    _spec(
        "write_file",
        "创建新文件或整文件覆盖。覆盖已有文件前必须在本次任务完整 read_file，且原文件未改变；重要配置须确认差异。",
        {"path": {"type": "string"}, "content": {"type": "string"}, "mkdir": {"type": "boolean", "default": True}},
        ["path", "content"],
    ),
    _spec("screenshot", "截取当前屏幕到文件,返回图片路径。用于观察桌面状态后再操作。", {"path": {"type": "string", "description": "可选保存路径,默认 ~/.moss/screenshots/latest.png"}}),
]


async def _run_ok(*args: str, fallback: str) -> None:
    code, _, err = await run_process(*args)
    if code != 0:
        raise ControlError((err or b"").decode("utf-8", "replace")[:300] or fallback)


async def shell(command: str, cwd: str | None = None, timeout_sec: int = 60) -> str:
    cmd = (command or "").strip()
    if not cmd:
        raise ControlError("command 不能为空")
    if reason := _blocked(cmd):
        raise ControlError(reason)
    workdir = _resolve_path(cwd or str(_active_workdir()), must_exist=True)
    timeout = max(5, min(180, int(timeout_sec or 60)))
    control = current_run()
    mode = control.permission_mode or "strict"
    need_approval = mode == "strict" or (mode == "balanced" and not _is_safe_readonly_shell(cmd))
    if need_approval:
        await control.approve("shell", "运行本机命令", f"工作目录：{workdir}\n\n{cmd}")
    child_env = {k: v for k, v in os.environ.items() if k != "MOSS_TOKEN"}
    child_env["LANG"] = os.environ.get("LANG", "en_US.UTF-8")
    try:
        code, stdout_b, stderr_b = await run_process("/bin/sh", "-c", cmd, cwd=str(workdir), env=child_env, timeout=timeout)
    except asyncio.TimeoutError:
        raise ControlError(f"命令超时({timeout}s)，进程已回收: {cmd[:120]}")
    stdout = (stdout_b or b"").decode("utf-8", "replace")
    stderr = (stderr_b or b"").decode("utf-8", "replace")
    out = [f"exit_code: {code}", f"cwd: {workdir}", "--- stdout ---", stdout[-12000:] if stdout else "(empty)"]
    if stderr.strip():
        out.extend(["--- stderr ---", stderr[-6000:]])
    return "\n".join(out)


async def open_url(url: str) -> str:
    u = (url or "").strip()
    if not re.match(r"^https?://", u, re.I):
        raise ControlError("url 必须以 http(s):// 开头")
    await _run_ok("open", u, fallback="open 失败")
    return f"已打开: {u}"


async def open_path(path: str, app: str | None = None) -> str:
    p = _resolve_path(path, must_exist=True)
    args = ["open", *(["-a", app.strip()] if app else []), str(p)]
    await _run_ok(*args, fallback="open 失败")
    return f"已打开: {p}" + (f" (via {app})" if app else "")


async def list_dir(path: str = ".", limit: int = 80) -> str:
    p = _resolve_path(path or ".", must_exist=True)
    if not p.is_dir():
        raise ControlError(f"不是目录: {p}")
    entries = sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))
    lim = max(1, min(200, int(limit or 80)))
    lines = [f"{p} ({len(entries)} items, showing {min(lim, len(entries))})"]
    for item in entries[:lim]:
        try:
            size = item.stat().st_size if item.is_file() else "-"
        except Exception:
            size = "?"
        lines.append(f"- [{'dir' if item.is_dir() else 'file'}] {item.name}\t{size}")
    if len(entries) > lim:
        lines.append(f"... {len(entries) - lim} more")
    return "\n".join(lines)


async def find_files(pattern: str = "*", path: str = ".", limit: int = 80) -> str:
    root = _resolve_path(path or ".", must_exist=True)
    if not root.is_dir():
        raise ControlError(f"不是目录: {root}")
    lim = max(1, min(200, int(limit or 80)))
    pat = (pattern or "*").strip() or "*"
    matches: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
        for name in sorted(filenames):
            full = Path(dirpath) / name
            rel = str(full.relative_to(root))
            if fnmatch.fnmatch(name, pat) or fnmatch.fnmatch(rel, pat):
                matches.append(str(full))
                if len(matches) >= lim:
                    return "\n".join(matches) + f"\n... (reached limit {lim})"
    return "\n".join(matches) if matches else f"未在 {root} 下找到匹配 `{pat}` 的文件。"


async def grep_files(query: str, path: str = ".", glob: str = "", max_results: int = 50) -> str:
    q = (query or "").strip()
    if not q:
        raise ControlError("query 不能为空")
    root = _resolve_path(path or ".", must_exist=True)
    try:
        regex = re.compile(q, re.I)
    except re.error:
        regex = re.compile(re.escape(q), re.I)
    lim = max(1, min(120, int(max_results or 50)))
    hits: list[str] = []
    targets = [root] if root.is_file() else None
    if targets is None:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
            for name in sorted(filenames):
                if glob and not fnmatch.fnmatch(name, glob):
                    continue
                fp = Path(dirpath) / name
                if _private_path(fp):
                    continue
                try:
                    if fp.stat().st_size > 512_000:
                        continue
                    text = fp.read_bytes().decode("utf-8", "ignore")
                except Exception:
                    continue
                for idx, line in enumerate(text.splitlines(), 1):
                    if regex.search(line):
                        hits.append(f"{fp}:{idx}: {line.strip()[:160]}")
                        if len(hits) >= lim:
                            return "\n".join(hits) + f"\n... (reached limit {lim})"
    else:
        if _private_path(root):
            raise ControlError("运行凭证不能通过模型文件工具读取。")
        for idx, line in enumerate(root.read_bytes().decode("utf-8", "ignore").splitlines(), 1):
            if regex.search(line):
                hits.append(f"{root}:{idx}: {line.strip()[:160]}")
                if len(hits) >= lim:
                    break
    return "\n".join(hits) if hits else f"未找到匹配 `{q}` 的内容。"


def _private_path(p: Path) -> bool:
    return p in {(MOSS_HOME / "token").resolve(), (MOSS_HOME / ".env").resolve(), (MOSS_HOME / "config.json").resolve()}


def _protected_path(p: Path) -> bool:
    names = {".zshrc", ".bashrc", ".zprofile", ".bash_profile", ".profile", ".zshenv", ".env"}
    parts = set(p.parts)
    return p.name in names or p.name.startswith(".env.") or bool(parts & {".ssh", ".codex", ".claude", ".hermes", ".git", "LaunchAgents", "LaunchDaemons"})


async def read_file(path: str, max_chars: int = 24000) -> str:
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
    limit = max(500, min(80000, int(max_chars or 24000)))
    if len(text) > limit:
        control.reads.pop(p, None)
        return text[:limit] + f"\n\n...[truncated {len(text) - limit} chars；尚未完整读取，不能覆盖]"
    control.reads[p] = hashlib.sha256(raw).hexdigest()
    return text


async def _write_checked(path: str, data: str, *, mkdir: bool = True) -> tuple[Path, str]:
    p = _resolve_path(path, must_exist=False)
    if _private_path(p):
        raise ControlError("运行凭证不能通过模型文件工具修改。")
    control = current_run()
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
    diff = "".join(difflib.unified_diff((before or b"").decode("utf-8", "replace").splitlines(keepends=True), data.splitlines(keepends=True), fromfile=str(p), tofile=str(p)))
    if _protected_path(p):
        if len(diff) > 30000:
            raise ControlError("配置修改过大，无法完整展示差异；请缩小本次修改。")
        await control.approve("protected_file", "修改重要配置", diff or str(p), allow_session_scope=False)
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
    return p, diff


async def write_file(path: str, content: str, mkdir: bool = True) -> str:
    data = content if isinstance(content, str) else str(content)
    p, diff = await _write_checked(path, data, mkdir=mkdir)
    note = f"\n\n```diff\n{diff[:4000]}\n```" if diff else ""
    return f"已写入 {p} ({len(data)} chars){note}"


async def edit_file(path: str, old_text: str, new_text: str, replace_all: bool = False) -> str:
    p = _resolve_path(path, must_exist=True)
    if _private_path(p):
        raise ControlError("运行凭证不能通过模型文件工具修改。")
    if not p.is_file():
        raise ControlError(f"不是文件: {p}")
    control = current_run()
    if p not in control.reads:
        raise ControlError("编辑前必须在本次任务中用 read_file 完整读取此文件。")
    current_text = p.read_bytes().decode("utf-8", "replace")
    if not old_text:
        raise ControlError("old_text 不能为空")
    count = current_text.count(old_text)
    if count == 0:
        raise ControlError("未在文件中找到完全匹配的 old_text，请核对缩进与空格。")
    if count > 1 and not replace_all:
        raise ControlError(f"old_text 匹配了 {count} 处；请提供更多上下文或设 replace_all=true。")
    updated = current_text.replace(old_text, new_text) if replace_all else current_text.replace(old_text, new_text, 1)
    written, diff = await _write_checked(path, updated, mkdir=False)
    # 局部编辑后更新已读哈希，方便模型对同一文件做连续精准改动。
    control.reads[written] = hashlib.sha256(updated.encode("utf-8")).hexdigest()
    return f"已精准修改 {written} ({count if replace_all else 1} 处)\n\n```diff\n{diff[:4000]}\n```"


async def screenshot(path: str | None = None) -> str:
    out = _resolve_path(path, must_exist=False) if path else (MOSS_HOME / "screenshots" / "latest.png")
    out.parent.mkdir(parents=True, exist_ok=True)
    await _run_ok("screencapture", "-x", str(out), fallback="截屏失败。请在系统设置→隐私与安全性→屏幕录制中允许莫丝。")
    if not out.exists():
        raise ControlError("截屏失败。请在系统设置→隐私与安全性→屏幕录制中允许莫丝。")
    return f"截屏已保存: {out} ({out.stat().st_size} bytes)"


def control_dispatch():
    return {
        "shell": lambda a: shell(a.get("command", ""), a.get("cwd"), a.get("timeout_sec", 60)),
        "open_url": lambda a: open_url(a.get("url", "")),
        "open_path": lambda a: open_path(a.get("path", ""), a.get("app")),
        "list_dir": lambda a: list_dir(a.get("path", "."), a.get("limit", 80)),
        "find_files": lambda a: find_files(a.get("pattern", "*"), a.get("path", "."), a.get("limit", 80)),
        "grep_files": lambda a: grep_files(a.get("query", ""), a.get("path", "."), a.get("glob", ""), a.get("max_results", 50)),
        "read_file": lambda a: read_file(a.get("path", ""), a.get("max_chars", 24000)),
        "edit_file": lambda a: edit_file(a.get("path", ""), a.get("old_text", ""), a.get("new_text", ""), bool(a.get("replace_all", False))),
        "write_file": lambda a: write_file(a.get("path", ""), a.get("content", ""), a.get("mkdir", True)),
        "screenshot": lambda a: screenshot(a.get("path")),
    }
