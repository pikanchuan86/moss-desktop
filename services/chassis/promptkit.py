"""丁元英上下文组装器（AssembledContext）：SOUL + 品牌语境 + 竞品 + 用户记忆 + 知识/情报 + 技能。"""

from __future__ import annotations

import datetime

from config_store import format_brand_context, read_soul_text
from memory_engine import relevant_memories
from skills import discover_skills
from store import get_session, list_competitors, list_intel_insights, list_knowledge, list_messages

_WORKING_RULES = """

【云端市场大师工作铁律】
1. 事实可溯源：涉及行业数据、新闻或竞品动态时，先调用 `intel_search` / `knowledge_search` / `competitor_lookup` / `web_search` 核实并给出出处；拿不到可靠数据时直接说明「暂缺可靠数据」，严禁编造数字。
2. 结论与 So What 先行：任何分析必须先给核心判断，再回答「与我何干」以及 2–3 条具体可执行动作，绝不堆砌空话素材。
3. 品牌安全自检：输出正式推广文案、公关口径或对外报告前，主动调用 `brand_safety_check` 过三层安检；需要沉淀成正式文档时用 `report_draft` 投递到用户收件箱。
4. 严格命名空间：用户偏好用 `memory_write` 写入本人记忆；绝不混淆或推测其他用户的资料。"""

_TOOL_STATUS = {
    "knowledge_search": "正在检索营销知识库…",
    "intel_search": "正在调取最新市场情报…",
    "competitor_lookup": "正在比对竞品档案…",
    "web_search": "正在联网核实实时动态…",
    "web_fetch": "正在读取来源原文…",
    "brand_safety_check": "正在执行三层安检闸门…",
    "report_draft": "正在生成正式成果投递至收件箱…",
    "memory_write": "正在记下你的偏好…",
    "memory_list": "正在翻看你的个人记忆…",
}


def load_soul() -> str:
    text, _ = read_soul_text()
    return text.strip()


def system_prompt(*, user_id: str, query: str = "", active_skill: dict | None = None, session_summary: str = "") -> str:
    parts = [load_soul(), _WORKING_RULES]
    if bc := format_brand_context():
        parts.append(f"\n\n【当前品牌与业务语境】\n{bc}")
    comps = list_competitors()[:8]
    if comps:
        comp_lines = [f"- {c['name']}（{c.get('category') or '竞品'}）：{c.get('positioning') or c.get('watch_points') or '重点关注'}" for c in comps]
        parts.append("\n\n【核心竞品雷达】\n" + "\n".join(comp_lines))
    if session_summary:
        parts.append(f"\n\n【早期对话压缩摘要】\n{session_summary}")
    memories = relevant_memories(user_id, query, limit=18)
    if mem_lines := [f"- [{m.get('kind', 'note')}] {m['content']}" for m in memories if m.get("content")]:
        parts.append("\n\n【当前用户专属记忆】\n" + "\n".join(mem_lines))
    top_knowledge = list_knowledge(status="approved", query=query[:32], limit=3) if query else []
    if top_knowledge:
        parts.append("\n\n【相关已审核知识片段】\n" + "\n".join(f"- 《{k['title']}》：{k['content'][:260]}" for k in top_knowledge))
    recent_intel = list_intel_insights(review_status="published", limit=3)
    if recent_intel:
        parts.append("\n\n【近期过审市场情报】\n" + "\n".join(f"- [{i['severity']}] {i['item_title']}：{i['summary'][:120]}" for i in recent_intel))
    skills = discover_skills()
    if skills:
        parts.append("\n\n【可用营销技能】\n" + "\n".join(f"- /{s['name']}: {s['description']}" for s in skills[:16]))
    if active_skill:
        parts.append(f"\n\n【已激活技能: /{active_skill['name']}】\n请严格按以下专业流程交付：\n{active_skill['content']}")
    return "".join(parts)


def build_messages(user_id: str, session_id: str, user_text: str = "", attachments: list[dict] | None = None) -> list[dict]:
    messages = []
    for item in list_messages(user_id, session_id, limit=40)[-18:]:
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
        messages[-1]["content"] = f"(今天是 {today}。涉及会变化的市场事实请先查证再给结论。)\n\n" + messages[-1]["content"]
    return messages


def session_summary_for(user_id: str, session_id: str) -> str:
    if not session_id:
        return ""
    s = get_session(user_id, session_id)
    return str((s or {}).get("summary") or "")


def tool_status(name: str) -> str:
    return _TOOL_STATUS.get(name, f"正在调用工具 {name}…")
