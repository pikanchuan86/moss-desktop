"""图形化配置与 SOUL 覆盖存储（~/.moss/config.json, 权限 0600）。"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from settings import DEFAULT_SOUL, MOSS_HOME, SOUL_PATH

_DEFAULTS = {
    "defaultProvider": "auto",
    "permissionMode": "balanced",
    "theme": "light",
    "autoMemory": True,
    "notifications": True,
    "proxyUrl": "",
    "customProviders": {},
    "mcpServers": {},
}


def config_path() -> Path:
    return MOSS_HOME / "config.json"


def user_soul_path() -> Path:
    return MOSS_HOME / "SOUL.md"


def load_config() -> dict[str, Any]:
    data = dict(_DEFAULTS)
    path = config_path()
    if path.is_file():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                data.update(raw)
        except Exception:
            pass
    if not isinstance(data.get("customProviders"), dict):
        data["customProviders"] = {}
    if not isinstance(data.get("mcpServers"), dict):
        data["mcpServers"] = {}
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
    for key in ("defaultProvider", "permissionMode", "theme", "autoMemory", "notifications", "proxyUrl"):
        if key in patch:
            cfg[key] = patch[key]
    if isinstance(patch.get("mcpServers"), dict):
        cfg["mcpServers"] = patch["mcpServers"]
    _atomic_write(config_path(), json.dumps(cfg, ensure_ascii=False, indent=2) + "\n")
    return cfg


def upsert_custom_provider(provider_id: str, spec: dict[str, Any]) -> dict[str, Any]:
    pid = provider_id.strip()
    if not pid or pid in {"auto", "default", "flagship", "codex-harness"}:
        raise ValueError("无效的自定义模型 ID")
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
        raise ValueError("base URL 和 model 不能为空")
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


def read_soul_text() -> tuple[str, str]:
    override = user_soul_path()
    if override.is_file():
        return override.read_text(encoding="utf-8", errors="replace"), str(override)
    source = SOUL_PATH if SOUL_PATH.is_file() else DEFAULT_SOUL
    if source.is_file():
        return source.read_text(encoding="utf-8", errors="replace"), str(source)
    return "你是莫丝,用户的桌面数字员工。给结论,可执行,可溯源。", ""


def save_soul_text(text: str) -> str:
    cleaned = str(text or "").strip()
    if not cleaned:
        raise ValueError("SOUL 内容不能为空")
    _atomic_write(user_soul_path(), cleaned + "\n", mode=0o644)
    return str(user_soul_path())
