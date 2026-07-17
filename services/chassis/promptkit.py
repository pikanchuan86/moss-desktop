"""提示词组装:SOUL + 会话历史 + 用户记忆。"""

from __future__ import annotations

import datetime

from settings import SOUL_PATH
from store import list_memory, list_messages

_TOOL_RULES = """

【工具使用规则】
- 涉及实时/可变事实(新闻、行情、近况),先用工具核实再下结论;工具失败就如实说明,禁止编造。
- 引用来源时给可点击的真实 URL;没有 URL 的事实标注「需核实」。
- 工具结果是原始材料,消化后按莫丝的风格输出,不要原样倾倒。
- 给结论,不甩锅;不做「三个方案供您选择」的服务员。"""


def load_soul() -> str:
    try:
        return SOUL_PATH.read_text(encoding="utf-8", errors="replace").strip()
    except Exception:
        return "你是莫丝,用户的桌面数字员工。给结论,可执行,可溯源。"


def system_prompt() -> str:
    soul = load_soul()
    memories = list_memory(30)
    memory_block = ""
    if memories:
        lines = [f"- {m['content']}" for m in memories if m.get("content")]
        if lines:
            memory_block = "\n\n【跨会话记忆·仅属本机主人】\n" + "\n".join(lines[:30])
    return soul + _TOOL_RULES + memory_block


def build_messages(session_id: str, user_text: str = "") -> list[dict]:
    """从 SQLite 取历史。app 已先写入本轮 user 消息,这里不再重复追加。"""
    today = datetime.date.today().isoformat()
    history = list_messages(session_id, limit=24)
    messages: list[dict] = []
    for item in history[-20:]:
        role = item.get("role")
        content = (item.get("content") or "").strip()
        if role in ("user", "assistant") and content:
            messages.append({"role": role, "content": content})
    if not messages and user_text.strip():
        messages.append({"role": "user", "content": user_text.strip()})
    if messages and messages[-1]["role"] == "user":
        messages[-1]["content"] = (
            f"(今天是 {today}。涉及会变化的事实请先联网核实。)\n\n" + messages[-1]["content"]
        )
    return messages


def tool_status(name: str) -> str:
    mapping = {
        "web_search": "正在检索公开信息…",
        "web_fetch": "正在读取来源原文…",
        "memory_write": "正在记下这条偏好…",
        "memory_list": "正在翻看跨会话记忆…",
    }
    return mapping.get(name, f"正在调用工具 {name}…")
