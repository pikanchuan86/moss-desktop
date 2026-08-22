"""从本机 Hermes profile / Codex CLI 读取 OAuth access_token(不写回密钥)。"""

from __future__ import annotations

import json
from pathlib import Path

HERMES_HOME = Path.home() / ".hermes"
CODEX_AUTH = Path.home() / ".codex" / "auth.json"


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _token_from_provider_block(block: dict) -> str:
    tokens = block.get("tokens") if isinstance(block, dict) else None
    if isinstance(tokens, dict):
        value = tokens.get("access_token") or tokens.get("accessToken") or ""
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _token_from_pool(auth: dict, provider: str) -> str:
    pool = (auth.get("credential_pool") or {}).get(provider) or []
    if not isinstance(pool, list):
        return ""
    # 优先 last_status 正常的条目
    ranked = []
    for entry in pool:
        if not isinstance(entry, dict):
            continue
        token = entry.get("access_token") or entry.get("accessToken") or ""
        if not isinstance(token, str) or not token.strip():
            continue
        status = str(entry.get("last_status") or "").lower()
        rank = 0 if status in ("", "ok", "fresh", "none", "null") else 1
        if status in ("exhausted", "error", "invalid", "revoked"):
            rank = 2
        ranked.append((rank, token.strip()))
    ranked.sort(key=lambda x: x[0])
    return ranked[0][1] if ranked else ""


def load_hermes_profile_token(profile: str, provider: str) -> tuple[str, str]:
    """返回 (access_token, source_label)。"""
    path = HERMES_HOME / "profiles" / profile / "auth.json"
    auth = _read_json(path)
    token = _token_from_pool(auth, provider)
    if token:
        return token, f"hermes:{profile}/pool:{provider}"
    block = (auth.get("providers") or {}).get(provider) or {}
    token = _token_from_provider_block(block)
    if token:
        return token, f"hermes:{profile}/providers:{provider}"
    return "", f"hermes:{profile}:missing"


def load_codex_cli_token() -> tuple[str, str]:
    auth = _read_json(CODEX_AUTH)
    tokens = auth.get("tokens") if isinstance(auth.get("tokens"), dict) else {}
    token = tokens.get("access_token") or ""
    if isinstance(token, str) and token.strip():
        return token.strip(), "codex-cli:~/.codex/auth.json"
    return "", "codex-cli:missing"


def load_flagship_codex_token() -> tuple[str, str]:
    """旗舰 GPT:优先达利欧 Hermes,过期则回退本机 Codex CLI。"""
    token, source = load_hermes_profile_token("daliou", "openai-codex")
    if token:
        return token, source
    token, source = load_codex_cli_token()
    if token:
        return token, source
    # 最后尝试默认 hermes home
    token, source = load_hermes_profile_token("default", "openai-codex")
    if token:
        return token, source
    root = _read_json(HERMES_HOME / "auth.json")
    token = _token_from_pool(root, "openai-codex") or _token_from_provider_block(
        (root.get("providers") or {}).get("openai-codex") or {}
    )
    if token:
        return token, "hermes:root/openai-codex"
    return "", "missing"


def load_advanced_xai_token() -> tuple[str, str]:
    """高级 Grok:sexreba(热巴) profile 的 xai-oauth。"""
    token, source = load_hermes_profile_token("sexreba", "xai-oauth")
    if token:
        return token, source
    return "", source


def describe_auth_readiness() -> dict:
    flagship_token, flagship_src = load_flagship_codex_token()
    advanced_token, advanced_src = load_advanced_xai_token()
    return {
        "flagship": {"ready": bool(flagship_token), "source": flagship_src},
        "advanced": {"ready": bool(advanced_token), "source": advanced_src},
    }
