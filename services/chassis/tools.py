"""丁元英云端专属安全工具集（零宿主机 shell/文件暴露，带 SSRF 防护与用户隔离）。"""

from __future__ import annotations

import html
import ipaddress
import json
import re
import socket
from urllib.parse import urlparse

import httpx

import settings
from run_control import current_run
from safety_gate import run_safety_gate
from store import (
    create_inbox_item, list_competitors, list_intel_insights, list_knowledge, list_memory, upsert_memory,
)


class ToolError(RuntimeError):
    pass


def _spec(name: str, description: str, properties: dict, required: list[str] | None = None) -> dict:
    params: dict = {"type": "object", "properties": properties}
    if required:
        params["required"] = required
    return {"name": name, "description": description, "parameters": params}


CLOUD_TOOLS = [
    _spec("knowledge_search", "检索已审核入库的营销方法论、SOP 与案例知识库。", {"query": {"type": "string", "description": "检索关键词"}, "category": {"type": "string", "description": "可选: methodology|case|sop|template"}, "limit": {"type": "integer", "default": 5}}, ["query"]),
    _spec("intel_search", "检索已通过三层安检的行业/竞品情报洞察（附出处链接）。", {"query": {"type": "string", "description": "关键词"}, "severity": {"type": "string", "description": "可选: alert|daily|weekly"}, "limit": {"type": "integer", "default": 6}}, ["query"]),
    _spec("competitor_lookup", "查询团队录入的竞品档案（定位、优劣势、重点盯防维度）。留空则返回全部竞品。", {"name": {"type": "string", "default": ""}}),
    _spec("web_search", "联网搜索最新行业新闻、市场数据与竞品公开动态（返回标题/摘要/URL）。", {"query": {"type": "string"}, "max_results": {"type": "integer", "default": 5}}, ["query"]),
    _spec("web_fetch", "安全抓取公开网页 URL 正文文本用于核实来源原文（禁止访问内网地址）。", {"url": {"type": "string"}}, ["url"]),
    _spec("brand_safety_check", "对营销文案或洞察报告运行三层安检（事实溯源、数据一致性、广告法与品牌违禁词扫描）。", {"text": {"type": "string"}, "citations": {"type": "array", "items": {"type": "object"}}}, ["text"]),
    _spec("report_draft", "将正式市场报告、竞品分析或策划方案投递到当前用户的成果收件箱。", {"title": {"type": "string"}, "summary": {"type": "string"}, "content": {"type": "string"}, "kind": {"type": "string", "default": "report"}}, ["title", "content"]),
    _spec("memory_write", "记住当前用户的长期偏好、关注维度或被否结论（严格写入本人命名空间）。", {"content": {"type": "string"}, "kind": {"type": "string", "default": "preference"}}, ["content"]),
    _spec("memory_list", "列出当前用户本人的跨会话记忆。", {"limit": {"type": "integer", "default": 20}}),
]

_proxy_client: httpx.AsyncClient | None = None
_TAG_RE = re.compile(r"<(script|style|noscript)[\s\S]*?</\1>|<[^>]+>", re.I)


def proxy_client() -> httpx.AsyncClient:
    global _proxy_client
    if _proxy_client is None:
        _proxy_client = httpx.AsyncClient(
            proxy=settings.PROXY_URL or None,
            timeout=httpx.Timeout(25.0, connect=8.0),
            follow_redirects=True,
            headers={"User-Agent": "Mozilla/5.0 (DingYuanying-Cloud-Agent/1.0)"},
        )
    return _proxy_client


def _assert_public_url(url: str) -> str:
    u = (url or "").strip()
    parsed = urlparse(u)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ToolError("URL 必须为合法的 http(s):// 公网地址")
    host = parsed.hostname.lower()
    if host in {"localhost", "127.0.0.1", "::1", "0.0.0.0"} or host.endswith(".local") or host.endswith(".internal"):
        raise ToolError("云端安全策略禁止抓取本机或内网地址")
    try:
        infos = socket.getaddrinfo(host, None)
        for info in infos:
            ip = ipaddress.ip_address(info[4][0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                raise ToolError("云端安全策略禁止访问内网 IP")
    except ToolError:
        raise
    except Exception:
        pass
    return u


async def knowledge_search(query: str, category: str = "", limit: int = 5) -> str:
    items = list_knowledge(status="approved", category=category, query=query, limit=max(1, min(15, int(limit or 5))))
    if not items:
        items = list_knowledge(status="approved", category=category, limit=max(1, min(6, int(limit or 5))))
    if not items:
        return "知识库暂无已审核条目。"
    run = current_run()
    lines = []
    for k in items:
        run.add_citation(k["title"], source=f"知识库:{k['category']}")
        lines.append(f"### [{k['category']}] {k['title']}\n来源：{k.get('source') or '团队知识库'}\n{k['content'][:1200]}")
    return "\n\n".join(lines)


async def intel_search(query: str, severity: str = "", limit: int = 6) -> str:
    items = list_intel_insights(review_status="published", severity=severity, query=query, limit=max(1, min(15, int(limit or 6))))
    if not items:
        return "情报库暂无匹配的已发布洞察。"
    run = current_run()
    lines = []
    for item in items:
        run.add_citation(item["item_title"], url=item.get("item_url") or "", source=item.get("source_name") or "情报库")
        lines.append(
            f"- [{item['severity']}] **{item['item_title']}**（相关度 {item['relevance_score']}）\n"
            f"  摘要：{item['summary']}\n  与我何干：{item['so_what']}\n  来源：{item.get('item_url') or item.get('source_name')}"
        )
    return "\n".join(lines)


async def competitor_lookup(name: str = "") -> str:
    items = list_competitors()
    if name.strip():
        q = name.strip().lower()
        items = [c for c in items if q in c["name"].lower() or q in (c.get("category") or "").lower()]
    if not items:
        return "暂未录入匹配的竞品档案。可在「知识与竞品」页面添加。"
    lines = []
    for c in items:
        lines.append(
            f"### {c['name']} ({c.get('category') or '未分类'})\n"
            f"- 官网：{c.get('website') or '—'}\n- 定位：{c.get('positioning') or '—'}\n"
            f"- 优势：{c.get('strengths') or '—'}\n- 弱点：{c.get('weaknesses') or '—'}\n- 重点盯防：{c.get('watch_points') or '—'}"
        )
    return "\n\n".join(lines)


async def web_search(query: str, max_results: int = 5) -> str:
    if not settings.TAVILY_KEY:
        raise ToolError("web_search 未配置 TAVILY_API_KEY；请基于知识库/情报库或提供具体公开 URL。")
    resp = await proxy_client().post(
        "https://api.tavily.com/search",
        json={"api_key": settings.TAVILY_KEY, "query": query, "max_results": max(1, min(8, int(max_results or 5))), "include_answer": False},
    )
    if resp.status_code != 200:
        raise ToolError(f"web_search HTTP {resp.status_code}: {resp.text[:200]}")
    results = resp.json().get("results") or []
    if not results:
        return "没有搜到公开结果。"
    run = current_run()
    lines = []
    for r in results:
        run.add_citation(r.get("title") or query, url=r.get("url") or "")
        lines.append(f"- {r.get('title', '')}\n  {str(r.get('content', ''))[:300]}\n  URL: {r.get('url', '')}")
    return "\n".join(lines)


async def web_fetch(url: str) -> str:
    safe_url = _assert_public_url(url)
    resp = await proxy_client().get(safe_url)
    if resp.status_code >= 400:
        raise ToolError(f"web_fetch HTTP {resp.status_code}")
    text = html.unescape(re.sub(r"\s+", " ", _TAG_RE.sub(" ", resp.text))).strip()
    current_run().add_citation(safe_url, url=safe_url)
    return text[:6000] if text else "(页面无可读文本)"


async def brand_safety_check(text: str, citations: list | None = None) -> str:
    run = current_run()
    cits = citations if isinstance(citations, list) and citations else run.citations
    report = run_safety_gate(text, citations=cits, require_citation=False)
    return json.dumps(report, ensure_ascii=False, indent=2)


async def report_draft(title: str, content: str, summary: str = "", kind: str = "report") -> str:
    run = current_run()
    gate = run_safety_gate(content, citations=run.citations, require_citation=False)
    if not gate["layers"]["brand_safety"]["ok"]:
        raise ToolError(f"报告未通过品牌安全扫描：{'; '.join(gate['issues'])}。请修改措辞后重试。")
    item = create_inbox_item(
        run.user_id, title, content, kind=kind or "report", summary=summary,
        session_id=run.session_id, citations=run.citations,
    )
    return f"已生成成果并投递至你的收件箱：{item['title']} (id={item['id'][:8]})"


async def memory_write(content: str, kind: str = "preference") -> str:
    if not (content or "").strip():
        raise ToolError("content 不能为空")
    item = upsert_memory(current_run().user_id, content.strip(), kind=(kind or "preference")[:40])
    return f"已记住({item['id'][:8]}): {item['content']}"


async def memory_list(limit: int = 20) -> str:
    items = list_memory(current_run().user_id, max(1, min(50, int(limit or 20))))
    return "\n".join(f"- [{m['kind']}] {m['content']}" for m in items) if items else "你暂无跨会话记忆。"


async def tools_for_intent(_intent: str = "normal"):
    dispatch = {
        "knowledge_search": lambda a: knowledge_search(a.get("query", ""), a.get("category", ""), a.get("limit", 5)),
        "intel_search": lambda a: intel_search(a.get("query", ""), a.get("severity", ""), a.get("limit", 6)),
        "competitor_lookup": lambda a: competitor_lookup(a.get("name", "")),
        "web_search": lambda a: web_search(a.get("query", ""), a.get("max_results", 5)),
        "web_fetch": lambda a: web_fetch(a.get("url", "")),
        "brand_safety_check": lambda a: brand_safety_check(a.get("text", ""), a.get("citations")),
        "report_draft": lambda a: report_draft(a.get("title", "市场报告"), a.get("content", ""), a.get("summary", ""), a.get("kind", "report")),
        "memory_write": lambda a: memory_write(a.get("content", ""), a.get("kind", "preference")),
        "memory_list": lambda a: memory_list(a.get("limit", 20)),
    }
    return list(CLOUD_TOOLS), dispatch
