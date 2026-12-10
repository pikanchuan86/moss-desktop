"""三层安检硬闸门：1) 事实溯源 2) 数据核对 3) 品牌安全与广告法违禁词扫描。"""

from __future__ import annotations

import re
from typing import Any

from config_store import load_config

_NUM_RE = re.compile(r"(?<![0-9.])\d+(?:\.\d+)?(?:%|万元|亿元|万|亿|元|美元|[kmb])?(?![0-9.])", re.I)


def run_safety_gate(
    text: str,
    *,
    citations: list[dict[str, Any]] | None = None,
    source_text: str = "",
    require_citation: bool = True,
) -> dict[str, Any]:
    """返回 {passed: bool, layers: {...}, issues: [...]}。不过闸不允许自动推送。"""
    body = (text or "").strip()
    cits = [c for c in (citations or []) if isinstance(c, dict)]
    issues: list[str] = []

    # 1. 功能/事实溯源检查
    valid_cits = [
        c for c in cits
        if re.match(r"^https?://", str(c.get("url") or "")) or str(c.get("source") or "").strip()
    ]
    fact_ok = (not require_citation) or bool(valid_cits)
    if not fact_ok:
        issues.append("缺少可溯源的事实出处（需附带原文链接或知识库来源）。")

    # 2. 数据一致性检查（当提供源文本时，核对关键数字是否全部来自源文本）
    unverified_numbers: list[str] = []
    if source_text.strip():
        src_nums = set(_NUM_RE.findall(source_text))
        out_nums = [n for n in _NUM_RE.findall(body) if len(n) >= 2 or "%" in n]
        unverified_numbers = sorted({n for n in out_nums if n not in src_nums})[:10]
    data_ok = len(unverified_numbers) == 0
    if not data_ok:
        issues.append(f"存在原文未出现的数字（需人工核对）：{', '.join(unverified_numbers)}")

    # 3. 品牌安全与违禁词扫描
    forbidden = load_config().get("forbiddenTerms") or []
    hits = [term for term in forbidden if term and term.lower() in body.lower()]
    brand_ok = len(hits) == 0
    if not brand_ok:
        issues.append(f"命中品牌安全/违禁词：{', '.join(hits)}")

    passed = fact_ok and data_ok and brand_ok
    return {
        "passed": passed,
        "layers": {
            "fact_citation": {"ok": fact_ok, "citationCount": len(valid_cits)},
            "data_consistency": {"ok": data_ok, "unverifiedNumbers": unverified_numbers},
            "brand_safety": {"ok": brand_ok, "hits": hits},
        },
        "issues": issues,
    }
