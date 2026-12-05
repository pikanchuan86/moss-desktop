"""桌面工具:联网检索 + 本机记忆 + 本机控制桥。"""

from __future__ import annotations

import html
import re

import httpx

from desktop_control import CONTROL_TOOLS, ControlError, control_dispatch
from run_control import ApprovalDenied
from settings import PROXY_URL, TAVILY_KEY
from store import list_memory, upsert_memory


class ToolError(RuntimeError):
    pass


_WEB_TOOLS = [
    {
        "name": "web_search",
        "description": "联网搜索。用于核实实时/可变的事实(新闻、数据、近况)。返回标题+摘要+URL。",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "搜索关键词"},
                "max_results": {"type": "integer", "default": 5},
            },
            "required": ["query"],
        },
    },
    {
        "name": "web_fetch",
        "description": "抓取一个网页 URL 的正文文本(截断)。用于读取来源原文。",
        "parameters": {
            "type": "object",
            "properties": {"url": {"type": "string"}},
            "required": ["url"],
        },
    },
    {
        "name": "memory_write",
        "description": "把应跨会话记住的偏好/事实写入本机记忆(只写主人命名空间)。",
        "parameters": {
            "type": "object",
            "properties": {
                "content": {"type": "string", "description": "要记住的一句话"},
                "kind": {"type": "string", "description": "note|preference|fact", "default": "note"},
            },
            "required": ["content"],
        },
    },
    {
        "name": "memory_list",
        "description": "列出本机跨会话记忆。",
        "parameters": {
            "type": "object",
            "properties": {"limit": {"type": "integer", "default": 20}},
        },
    },
]

_proxy_client: httpx.AsyncClient | None = None


def proxy_client() -> httpx.AsyncClient:
    global _proxy_client
    if _proxy_client is None:
        _proxy_client = httpx.AsyncClient(
            proxy=PROXY_URL or None,
            timeout=httpx.Timeout(30.0, connect=10.0),
            follow_redirects=True,
            headers={"User-Agent": "Mozilla/5.0 (moss-desktop)"},
        )
    return _proxy_client


async def web_search(query: str, max_results: int = 5) -> str:
    if not TAVILY_KEY:
        raise ToolError("web_search 未配置(缺 TAVILY_API_KEY)")
    resp = await proxy_client().post(
        "https://api.tavily.com/search",
        json={
            "api_key": TAVILY_KEY,
            "query": query,
            "max_results": max(1, min(8, int(max_results or 5))),
            "include_answer": False,
        },
    )
    if resp.status_code != 200:
        raise ToolError(f"web_search HTTP {resp.status_code}: {resp.text[:200]}")
    results = resp.json().get("results") or []
    if not results:
        return "没有搜到结果。"
    lines = []
    for item in results:
        lines.append(
            f"- {item.get('title', '')}\n  {str(item.get('content', ''))[:300]}\n  URL: {item.get('url', '')}"
        )
    return "\n".join(lines)


_TAG_RE = re.compile(r"<(script|style|noscript)[\s\S]*?</\1>|<[^>]+>", re.I)


async def web_fetch(url: str) -> str:
    if not re.match(r"^https?://", url or "", re.I):
        raise ToolError("URL 必须以 http(s):// 开头")
    resp = await proxy_client().get(url)
    if resp.status_code >= 400:
        raise ToolError(f"web_fetch HTTP {resp.status_code}")
    text = _TAG_RE.sub(" ", resp.text)
    text = html.unescape(re.sub(r"\s+", " ", text)).strip()
    if not text:
        return "(页面无可读文本)"
    return text[:6000]


async def memory_write(content: str, kind: str = "note") -> str:
    if not (content or "").strip():
        raise ToolError("content 不能为空")
    item = upsert_memory(content.strip(), kind=(kind or "note")[:40])
    return f"已记住({item['id'][:8]}): {item['content']}"


async def memory_list(limit: int = 20) -> str:
    items = list_memory(max(1, min(50, int(limit or 20))))
    if not items:
        return "暂无跨会话记忆。"
    return "\n".join(f"- [{m['kind']}] {m['content']}" for m in items)


async def _wrap_control(coro):
    try:
        return await coro
    except (ControlError, ApprovalDenied) as exc:
        raise ToolError(str(exc)) from exc


async def tools_for_intent(_intent: str = "normal"):
    specs = list(_WEB_TOOLS) + list(CONTROL_TOOLS)
    dispatch = {
        "web_search": lambda a: web_search(a.get("query", ""), a.get("max_results", 5)),
        "web_fetch": lambda a: web_fetch(a.get("url", "")),
        "memory_write": lambda a: memory_write(a.get("content", ""), a.get("kind", "note")),
        "memory_list": lambda a: memory_list(a.get("limit", 20)),
    }
    for name, fn in control_dispatch().items():
        dispatch[name] = lambda a, _fn=fn: _wrap_control(_fn(a))
    return specs, dispatch
