"""提示词组装:SOUL + 工作区上下文 + 相关性记忆 + 历史摘要 + 技能指令。"""

from __future__ import annotations

import datetime
from pathlib import Path

from config_store import read_soul_text
from extensions import discover_skills, workspace_context_summary
from memory_engine import relevant_memories
from store import get_session, list_messages

_HOME = str(Path.home())

_TOOL_RULES = f"""

【本机环境】
- HOME = {_HOME}
- 读写路径优先使用绝对路径;工具返回了绝对路径时,后续回答必须复述该绝对路径,禁止改成「当前用户名」。

【高智商工作准则】
- 动手前先看清现状：查文件优先用 `find_files` / `grep_files` / `read_file`，修改代码优先用精准 `edit_file`（避免盲目整文件重写）。
- 改完必须自检：运行对应测试、构建或 diff 核实结果，绝不把没验证的猜测当结论。
- 涉及实时/可变事实，先用 `web_search` / `web_fetch` 核实；工具失败就如实说明，禁止编造。
- 遇到高风险或不可逆动作先说明影响；用户拒绝后不得换工具绕过。
- 先给清晰结论与关键依据，不啰嗦、不甩锅。"""

_TOOL_STATUS = {
    "web_search": "正在检索公开信息…",
    "web_fetch": "正在读取来源原文…",
    "memory_write": "正在记下这条偏好…",
    "memory_list": "正在翻看跨会话记忆…",
    "shell": "正在使用电脑终端…",
    "open_url": "正在打开网页…",
    "open_path": "正在打开本地文件…",
    "list_dir": "正在查看目录…",
    "find_files": "正在查找项目文件…",
    "grep_files": "正在检索代码与文档…",
    "read_file": "正在读取文件…",
    "edit_file": "正在精准修改文件…",
    "write_file": "正在写入文件…",
    "screenshot": "正在截取屏幕…",
}


def load_soul() -> str:
    text, _ = read_soul_text()
    return text.strip()


def system_prompt(*, query: str = "", working_dir: str = "", active_skill: dict | None = None, session_summary: str = "") -> str:
    parts = [load_soul(), _TOOL_RULES]
    if ws := workspace_context_summary(working_dir):
        parts.append(f"\n\n【当前任务工作区】\n{ws}")
    if session_summary:
        parts.append(f"\n\n【早期对话压缩摘要】\n{session_summary}")
    memories = relevant_memories(query, limit=24)
    if lines := [f"- [{m.get('kind', 'note')}] {m['content']}" for m in memories if m.get("content")]:
        parts.append("\n\n【跨会话记忆·按相关性召回】\n" + "\n".join(lines))
    skills = discover_skills(working_dir)
    if skills:
        skill_lines = [f"- /{s['name']}: {s['description']}" for s in skills[:20]]
        parts.append("\n\n【可用本机技能】\n" + "\n".join(skill_lines))
    if active_skill:
        parts.append(f"\n\n【已激活技能: /{active_skill['name']}】\n请严格遵循以下技能规范执行本次任务：\n{active_skill['content']}")
    return "".join(parts)


def build_messages(session_id: str, user_text: str = "", attachments: list[dict] | None = None) -> list[dict]:
    """从 SQLite 取近期历史，保留附件与日期锚点。"""
    messages = []
    for item in list_messages(session_id, limit=40)[-20:]:
        role = item.get("role")
        content = (item.get("content") or "").strip()
        atts = item.get("attachments") or []
        if role in ("user", "assistant") and (content or atts):
            msg: dict = {"role": role, "content": content}
            if atts:
                msg["attachments"] = atts
            messages.append(msg)
    if not messages and (user_text.strip() or attachments):
        msg = {"role": "user", "content": user_text.strip()}
        if attachments:
            msg["attachments"] = attachments
        messages.append(msg)
    if messages and messages[-1]["role"] == "user":
        today = datetime.date.today().isoformat()
        messages[-1]["content"] = f"(今天是 {today}。涉及会变化的事实请先联网核实。)\n\n" + messages[-1]["content"]
    return messages


def session_summary_for(session_id: str) -> str:
    if not session_id:
        return ""
    s = get_session(session_id)
    return str((s or {}).get("summary") or "")


def tool_status(name: str) -> str:
    return _TOOL_STATUS.get(name, f"正在调用工具 {name}…")
