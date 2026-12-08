"""提示词组装:SOUL + 会话历史 + 用户记忆。"""

from __future__ import annotations

import datetime
from pathlib import Path

from settings import SOUL_PATH
from store import list_memory, list_messages

_HOME = str(Path.home())

_TOOL_RULES = f"""

【本机环境】
- HOME = {_HOME}
- 读写路径优先使用绝对路径;工具返回了绝对路径时,后续回答必须复述该绝对路径,禁止改成「当前用户名」。

【工具使用规则】
- 你具备本机控制能力(接近 Codex):`shell` / `open_url` / `open_path` / `read_file` / `write_file` / `list_dir` / `screenshot`。
- 主人要求打开网页、运行命令、读写文件时,**立刻调用工具执行**,不要只给命令让主人自己跑。
- 涉及实时/可变事实,先用 `web_search` / `web_fetch` 核实;没有 Tavily 时可用 `shell`+curl 或直接 `open_url`。
- 引用来源给真实 URL;工具失败就如实说明,禁止编造。
- 危险破坏性操作(清空磁盘、批量删系统目录等)不要做;普通的 `open`、编辑用户文件、跑开发命令是允许的。
- 给结论,不甩锅;先做后报。
- 回答里涉及路径时写绝对路径(例如 {_HOME}/.moss/...)."""

_TOOL_STATUS = {
    "web_search": "正在检索公开信息…",
    "web_fetch": "正在读取来源原文…",
    "memory_write": "正在记下这条偏好…",
    "memory_list": "正在翻看跨会话记忆…",
    "shell": "正在使用电脑终端…",
    "open_url": "正在打开网页…",
    "open_path": "正在打开本地文件…",
    "list_dir": "正在查看目录…",
    "read_file": "正在读取文件…",
    "write_file": "正在写入文件…",
    "screenshot": "正在截取屏幕…",
}


def load_soul() -> str:
    try:
        return SOUL_PATH.read_text(encoding="utf-8", errors="replace").strip()
    except Exception:
        return "你是莫丝,用户的桌面数字员工。给结论,可执行,可溯源。"


def system_prompt() -> str:
    lines = [f"- {m['content']}" for m in list_memory(30) if m.get("content")]
    memory_block = ("\n\n【跨会话记忆·仅属本机主人】\n" + "\n".join(lines[:30])) if lines else ""
    return load_soul() + _TOOL_RULES + memory_block


def build_messages(session_id: str, user_text: str = "") -> list[dict]:
    """从 SQLite 取历史。app 已先写入本轮 user 消息,这里不再重复追加。"""
    messages = [
        {"role": item["role"], "content": content}
        for item in list_messages(session_id, limit=24)[-20:]
        if item.get("role") in ("user", "assistant") and (content := (item.get("content") or "").strip())
    ]
    if not messages and user_text.strip():
        messages.append({"role": "user", "content": user_text.strip()})
    if messages and messages[-1]["role"] == "user":
        today = datetime.date.today().isoformat()
        messages[-1]["content"] = f"(今天是 {today}。涉及会变化的事实请先联网核实。)\n\n" + messages[-1]["content"]
    return messages


def tool_status(name: str) -> str:
    return _TOOL_STATUS.get(name, f"正在调用工具 {name}…")
