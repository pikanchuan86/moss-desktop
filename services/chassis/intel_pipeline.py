"""特劳特确定性情报管线：采集 → 规整去重 → 相关性过滤 → 解读 → 三层安检 → 分级推送/晨报。"""

from __future__ import annotations

import datetime
import hashlib
import html
import re
import xml.etree.ElementTree as ET
from typing import Any

import httpx

from config_store import format_brand_context, load_config
from providers import ProviderError, all_providers, choose_smart_provider, stream_turn
from safety_gate import run_safety_gate
from store import (
    create_inbox_item, create_intel_insight, insert_intel_item, list_competitors,
    list_intel_insights, list_sources, update_source,
)
from tools import _assert_public_url, proxy_client

_TAG_RE = re.compile(r"<(script|style|noscript)[\s\S]*?</\1>|<[^>]+>", re.I)


def _clean_html(raw: str) -> str:
    return html.unescape(re.sub(r"\s+", " ", _TAG_RE.sub(" ", raw or ""))).strip()


def _content_hash(url: str, title: str, content: str) -> str:
    key = (url.strip().lower() or title.strip().lower()) + "\n" + content.strip()[:500]
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def parse_rss_xml(xml_text: str, *, limit: int = 12) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    root = ET.fromstring(xml_text.encode("utf-8") if isinstance(xml_text, str) else xml_text)
    # RSS 2.0
    for node in root.findall(".//item")[:limit]:
        title = _clean_html(node.findtext("title") or "")
        link = (node.findtext("link") or "").strip()
        desc = _clean_html(node.findtext("description") or "")
        pub = (node.findtext("pubDate") or "").strip()
        if title:
            items.append({"title": title, "url": link, "content": desc or title, "published_at": pub})
    # Atom
    if not items:
        ns = "{http://www.w3.org/2005/Atom}"
        for entry in root.findall(f".//{ns}entry")[:limit]:
            title = _clean_html(entry.findtext(f"{ns}title") or "")
            link_el = entry.find(f"{ns}link")
            link = (link_el.attrib.get("href") if link_el is not None else "") or ""
            body = _clean_html(entry.findtext(f"{ns}summary") or entry.findtext(f"{ns}content") or "")
            pub = (entry.findtext(f"{ns}updated") or entry.findtext(f"{ns}published") or "").strip()
            if title:
                items.append({"title": title, "url": link.strip(), "content": body or title, "published_at": pub})
    return items


def _score_relevance(title: str, content: str, source_keywords: list[str]) -> tuple[int, str]:
    blob = (title + " " + content).lower()
    competitor_names = [c["name"].lower() for c in list_competitors() if c.get("name")]
    brand_words = [
        w.lower() for w in re.findall(r"[\u4e00-\u9fff]{2,6}|[a-zA-Z0-9]{3,}", format_brand_context())
    ]
    score = 35
    comp_hits = sum(1 for c in competitor_names if c in blob)
    kw_hits = sum(1 for kw in source_keywords if kw.lower() in blob)
    brand_hits = sum(1 for bw in set(brand_words) if bw in blob)
    score += comp_hits * 25 + kw_hits * 15 + min(brand_hits, 4) * 5
    score = max(10, min(100, score))
    if score >= 80 or comp_hits > 0:
        severity = "alert"
    elif score >= 50:
        severity = "daily"
    elif score >= 35:
        severity = "weekly"
    else:
        severity = "ignore"
    return score, severity


async def _interpret_item(client: httpx.AsyncClient, title: str, content: str, url: str) -> tuple[str, str, list[str]]:
    """优先用就绪模型做市场解读；若未配模型 Key，退化为确定性结构化摘要（不编造）。"""
    providers = all_providers()
    pid, _ = choose_smart_provider(title + "\n" + content[:300])
    cfg = providers.get(pid)
    if cfg and cfg.get("key"):
        prompt = (
            f"请作为资深市场总监解读以下公开情报，严格忠实原文，禁止捏造原文未出现的数字。\n"
            f"品牌语境：\n{format_brand_context()}\n\n"
            f"情报标题：{title}\n原文链接：{url}\n原文片段：{content[:2000]}\n\n"
            "请按如下三行格式输出：\n"
            "摘要：<一句话概括事实>\n"
            "与我何干：<结合品牌语境说明对我方的机会或威胁>\n"
            "建议动作：<1-2条具体可执行动作，用分号隔开>"
        )
        parts: list[str] = []
        try:
            async def _noop(_):
                pass
            async def _collect(t):
                parts.append(t)
            await stream_turn(client, cfg, "你是特劳特情报分析师，严格忠实原文事实。", [{"role": "user", "content": prompt}], [], _noop, _collect)
            out = "".join(parts).strip()
            summary = (re.search(r"摘要[：:]\s*(.+)", out) or [None, ""])[1].strip()
            so_what = (re.search(r"与我何干[：:]\s*(.+)", out) or [None, ""])[1].strip()
            act_raw = (re.search(r"建议动作[：:]\s*(.+)", out) or [None, ""])[1].strip()
            actions = [a.strip() for a in re.split(r"[;；\n]+", act_raw) if a.strip()][:3]
            if summary:
                return summary, so_what or "建议持续跟踪后续走势。", actions or ["持续观察竞品与行业反馈"]
        except (ProviderError, Exception):
            pass

    snippet = content.strip().replace("\n", " ")[:180]
    return (
        f"{title}：{snippet}" if snippet and snippet != title else title,
        "（确定性预筛模式，配置模型 API Key 后自动生成深度业务研判）",
        ["核查原文细节并评估是否纳入本周营销响应清单"],
    )


async def ingest_single_intel(
    client: httpx.AsyncClient,
    *,
    title: str,
    content: str,
    url: str = "",
    source_id: str = "",
    source_name: str = "手工录入",
    keywords: list[str] | None = None,
    published_at: str = "",
) -> dict[str, Any]:
    h = _content_hash(url, title, content)
    item = insert_intel_item(title, content, h, source_id=source_id, source_name=source_name, url=url, published_at=published_at)
    if not item:
        return {"duplicate": True, "title": title}
    score, severity = _score_relevance(title, content, keywords or [])
    summary, so_what, actions = await _interpret_item(client, title, content, url)
    citations = [{"title": title, "url": url, "source": source_name}]
    gate = run_safety_gate(
        f"{summary}\n{so_what}\n{' '.join(actions)}",
        citations=citations,
        source_text=f"{title}\n{content}",
        require_citation=True,
    )
    review_status = "published" if gate["passed"] else "pending_review"
    insight = create_intel_insight(
        item["id"],
        relevance_score=score,
        severity=severity,
        summary=summary,
        so_what=so_what,
        actions=actions,
        citations=citations,
        gate_status="passed" if gate["passed"] else "blocked",
        gate_report=gate,
        review_status=review_status,
    )
    return {"duplicate": False, "insight": insight}


async def run_intel_pipeline(client: httpx.AsyncClient, *, user_id: str = "") -> dict[str, Any]:
    """遍历启用的信息源：采集 → 去重 → 打分 → 解读 → 三层安检 → 入库与晨报摘要。"""
    sources = [s for s in list_sources() if s.get("enabled")]
    stats = {"sourcesChecked": len(sources), "ingested": 0, "duplicates": 0, "blocked": 0, "errors": []}
    new_insights: list[dict[str, Any]] = []

    for src in sources:
        try:
            safe_url = _assert_public_url(src["url"])
            resp = await proxy_client().get(safe_url)
            if resp.status_code >= 400:
                raise RuntimeError(f"HTTP {resp.status_code}")
            if src["kind"] == "rss":
                raw_items = parse_rss_xml(resp.text)
            else:
                text = _clean_html(resp.text)
                title_m = re.search(r"<title[^>]*>([\s\S]*?)</title>", resp.text, re.I)
                title = _clean_html(title_m.group(1)) if title_m else src["name"]
                raw_items = [{"title": title, "url": safe_url, "content": text[:3000], "published_at": ""}]
            update_source(src["id"], health="ok", last_ok_at=datetime.datetime.now(datetime.timezone.utc).isoformat(), last_error="")
            for entry in raw_items:
                res = await ingest_single_intel(
                    client,
                    title=entry["title"],
                    content=entry["content"],
                    url=entry.get("url") or safe_url,
                    source_id=src["id"],
                    source_name=src["name"],
                    keywords=src.get("keywords") or [],
                    published_at=entry.get("published_at") or "",
                )
                if res.get("duplicate"):
                    stats["duplicates"] += 1
                else:
                    ins = res["insight"]
                    stats["ingested"] += 1
                    if ins["gate_status"] != "passed":
                        stats["blocked"] += 1
                    new_insights.append(ins)
        except Exception as exc:
            err = str(exc)[:200]
            update_source(src["id"], health="error", last_error=err)
            stats["errors"].append({"source": src["name"], "error": err})

    if user_id and new_insights:
        published = [x for x in new_insights if x["review_status"] == "published"]
        if published:
            brief = format_morning_brief(published)
            create_inbox_item(
                user_id,
                f"市场情报晨报 · {datetime.date.today().isoformat()}（{len(published)} 条）",
                brief,
                kind="intel_brief",
                summary=f"本次采集新增 {len(published)} 条过审情报，{stats['blocked']} 条待人审。",
                citations=[c for x in published for c in (x.get("citations") or [])][:10],
            )
    return stats


def format_morning_brief(insights: list[dict[str, Any]] | None = None) -> str:
    items = insights if insights is not None else list_intel_insights(review_status="published", limit=10)
    if not items:
        return "暂无已过安检的市场情报。"
    lines = [f"# 特劳特市场情报简报（{datetime.date.today().isoformat()}）", ""]
    for idx, ins in enumerate(items[:10], 1):
        badge = {"alert": "🔴 快讯", "daily": "🔵 日报", "weekly": "⚪ 周报"}.get(ins.get("severity", "daily"), "🔵 日报")
        lines.append(f"## {idx}. {badge} {ins['item_title']}")
        lines.append(f"- **核心事实**：{ins['summary']}")
        lines.append(f"- **与我何干**：{ins['so_what']}")
        if ins.get("actions"):
            lines.append(f"- **建议动作**：{'；'.join(ins['actions'])}")
        if ins.get("item_url"):
            lines.append(f"- **原文溯源**：{ins['item_url']}")
        lines.append("")
    return "\n".join(lines).strip()
