"""特劳特云端配置中心：品牌语境、模型接入、违禁词库与 SOUL.md 管理。"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

import settings

_DEFAULTS: dict[str, Any] = {
    "defaultProvider": "auto",
    "theme": "light",
    "autoMemory": True,
    "brandContext": {
        "brandName": "我的品牌 / 业务线",
        "positioning": "请在设置中填写你的核心业务定位、产品矩阵与目标客群，特劳特会在每次分析与情报解读中自动结合。",
        "audience": "",
        "keyGoals": "",
        "tone": "专业、克制、重数据与洞察、给出可执行动作",
    },
    "forbiddenTerms": ["国家级", "世界第一", "绝对领先", "100%有效", "稳赚不赔", "内部机密"],
    "customProviders": {},
}


def config_path() -> Path:
    return settings.TROUT_HOME / "config.json"


def user_soul_path() -> Path:
    return settings.TROUT_HOME / "SOUL.md"


def load_config() -> dict[str, Any]:
    data = json.loads(json.dumps(_DEFAULTS))
    path = config_path()
    if path.is_file():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                data.update(raw)
        except Exception:
            pass
    if not isinstance(data.get("brandContext"), dict):
        data["brandContext"] = dict(_DEFAULTS["brandContext"])
    if not isinstance(data.get("customProviders"), dict):
        data["customProviders"] = {}
    if not isinstance(data.get("forbiddenTerms"), list):
        data["forbiddenTerms"] = list(_DEFAULTS["forbiddenTerms"])
    return data


def _atomic_write(path: Path, text: str, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            os.fchmod(handle.fileno(), mode)
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def save_config(patch: dict[str, Any]) -> dict[str, Any]:
    cfg = load_config()
    for key in ("defaultProvider", "theme", "autoMemory"):
        if key in patch:
            cfg[key] = patch[key]
    if isinstance(patch.get("brandContext"), dict):
        cfg["brandContext"] = {**cfg["brandContext"], **{k: str(v or "") for k, v in patch["brandContext"].items()}}
    if isinstance(patch.get("forbiddenTerms"), list):
        cfg["forbiddenTerms"] = [str(x).strip() for x in patch["forbiddenTerms"] if str(x).strip()][:200]
    _atomic_write(config_path(), json.dumps(cfg, ensure_ascii=False, indent=2) + "\n")
    return cfg


def upsert_custom_provider(provider_id: str, spec: dict[str, Any]) -> dict[str, Any]:
    pid = provider_id.strip()
    if not pid or pid == "auto":
        raise ValueError("无效的模型通道 ID")
    cfg = load_config()
    existing = cfg["customProviders"].get(pid) or {}
    key = str(spec.get("key") or "").strip() or str(existing.get("key") or "")
    entry = {
        "label": str(spec.get("label") or pid).strip(),
        "style": str(spec.get("style") or "openai").strip(),
        "base": str(spec.get("base") or "").strip(),
        "model": str(spec.get("model") or "").strip(),
        "key": key,
        "max_tokens": int(spec.get("max_tokens") or 8192),
        "auth": "custom-config",
    }
    if not entry["base"] or not entry["model"]:
        raise ValueError("Base URL 和模型名不能为空")
    cfg["customProviders"][pid] = entry
    _atomic_write(config_path(), json.dumps(cfg, ensure_ascii=False, indent=2) + "\n")
    return public_config(cfg)


def delete_custom_provider(provider_id: str) -> dict[str, Any]:
    cfg = load_config()
    cfg["customProviders"].pop(provider_id, None)
    _atomic_write(config_path(), json.dumps(cfg, ensure_ascii=False, indent=2) + "\n")
    return public_config(cfg)


def _mask_key(key: str) -> str:
    if not key:
        return ""
    return f"{key[:4]}…{key[-4:]}" if len(key) > 10 else "••••"


def public_config(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    data = dict(cfg or load_config())
    safe_providers = {}
    for pid, spec in (data.get("customProviders") or {}).items():
        if isinstance(spec, dict):
            k = str(spec.get("key") or "")
            safe_providers[pid] = {
                **{x: y for x, y in spec.items() if x != "key"},
                "hasKey": bool(k),
                "keyPreview": _mask_key(k),
            }
    data["customProviders"] = safe_providers
    return data


def format_brand_context() -> str:
    bc = load_config().get("brandContext") or {}
    lines = []
    for key, label in (("brandName", "品牌/业务"), ("positioning", "定位与产品"), ("audience", "目标客群"), ("keyGoals", "当前核心目标"), ("tone", "表达调性")):
        if val := str(bc.get(key) or "").strip():
            lines.append(f"- {label}：{val}")
    return "\n".join(lines)


def read_soul_text() -> tuple[str, str]:
    override = user_soul_path()
    if override.is_file():
        return override.read_text(encoding="utf-8", errors="replace"), str(override)
    source = settings.SOUL_PATH if settings.SOUL_PATH.is_file() else settings.DEFAULT_SOUL
    if source.is_file():
        return source.read_text(encoding="utf-8", errors="replace"), str(source)
    return "你是特劳特，洞察市场底层规律与商业格局的云端营销策略大师。结论先行、按规律办事、讲证据、可溯源。", ""


def save_soul_text(text: str) -> str:
    cleaned = str(text or "").strip()
    if not cleaned:
        raise ValueError("SOUL 内容不能为空")
    _atomic_write(user_soul_path(), cleaned + "\n", mode=0o644)
    return str(user_soul_path())
