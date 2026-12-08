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


def _extract_token(obj: dict) -> str:
    value = obj.get("access_token") or obj.get("accessToken") or ""
    return value.strip() if isinstance(value, str) else ""


def _token_from_provider_block(block: dict) -> str:
    tokens = block.get("tokens") if isinstance(block, dict) else None
    return _extract_token(tokens) if isinstance(tokens, dict) else ""


def _token_from_pool(auth: dict, provider: str) -> str:
    pool = (auth.get("credential_pool") or {}).get(provider) or []
    ranked = []
    for entry in (pool if isinstance(pool, list) else []):
        if isinstance(entry, dict) and (token := _extract_token(entry)):
            status = str(entry.get("last_status") or "").lower()
            rank = 0 if status in ("", "ok", "fresh", "none", "null") else (2 if status in ("exhausted", "error", "invalid", "revoked") else 1)
            ranked.append((rank, token))
    ranked.sort(key=lambda x: x[0])
    return ranked[0][1] if ranked else ""


def load_hermes_profile_token(profile: str, provider: str) -> tuple[str, str]:
    auth = _read_json(HERMES_HOME / "profiles" / profile / "auth.json")
    if token := _token_from_pool(auth, provider):
        return token, f"hermes:{profile}/pool:{provider}"
    if token := _token_from_provider_block((auth.get("providers") or {}).get(provider) or {}):
        return token, f"hermes:{profile}/providers:{provider}"
    return "", f"hermes:{profile}:missing"


def load_codex_cli_token() -> tuple[str, str]:
    tokens = _read_json(CODEX_AUTH).get("tokens")
    token = tokens.get("access_token", "").strip() if isinstance(tokens, dict) and isinstance(tokens.get("access_token"), str) else ""
    return (token, "codex-cli:~/.codex/auth.json") if token else ("", "codex-cli:missing")


def load_flagship_codex_token() -> tuple[str, str]:
    """旗舰 GPT:优先达利欧 Hermes,过期则回退本机 Codex CLI。"""
    for loader in (
        lambda: load_hermes_profile_token("daliou", "openai-codex"),
        load_codex_cli_token,
        lambda: load_hermes_profile_token("default", "openai-codex"),
    ):
        token, source = loader()
        if token:
            return token, source
    root = _read_json(HERMES_HOME / "auth.json")
    token = _token_from_pool(root, "openai-codex") or _token_from_provider_block((root.get("providers") or {}).get("openai-codex") or {})
    return (token, "hermes:root/openai-codex") if token else ("", "missing")


def load_advanced_xai_token() -> tuple[str, str]:
    return load_hermes_profile_token("sexreba", "xai-oauth")


def describe_auth_readiness() -> dict:
    flagship_token, flagship_src = load_flagship_codex_token()
    advanced_token, advanced_src = load_advanced_xai_token()
    return {
        "flagship": {"ready": bool(flagship_token), "source": flagship_src},
        "advanced": {"ready": bool(advanced_token), "source": advanced_src},
    }
