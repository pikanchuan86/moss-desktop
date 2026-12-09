"""莫丝底盘配置:环境变量 + ~/.moss/.env(可回退读 ~/.hermes/.env)。"""

import os
import secrets
from pathlib import Path

from local_auth import installation_token

MOSS_HOME = Path(os.environ.get("MOSS_HOME", Path.home() / ".moss")).expanduser()
HERMES_HOME = Path(os.environ.get("HERMES_HOME", Path.home() / ".hermes")).expanduser()


def _load_env_file(path: Path) -> None:
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            if (key := key.strip()) and key not in os.environ:
                os.environ[key] = value.strip().strip('"').strip("'")


def _first_env(*names: str) -> str:
    return next((v for n in names if (v := os.environ.get(n, "").strip())), "")


MOSS_HOME.mkdir(parents=True, exist_ok=True)
(MOSS_HOME / "logs").mkdir(parents=True, exist_ok=True)
_load_env_file(MOSS_HOME / ".env")
_load_env_file(HERMES_HOME / ".env")

PORT = int(os.environ.get("MOSS_PORT", "0"))
TOKEN = os.environ.get("MOSS_TOKEN", "").strip()
if not TOKEN or TOKEN == "moss-desktop-dev":
    TOKEN = installation_token(MOSS_HOME)
INSTANCE_ID = os.environ.get("MOSS_INSTANCE_ID") or secrets.token_hex(16)
ALLOWED_ORIGINS = tuple(v.strip() for v in os.environ.get("MOSS_ALLOWED_ORIGINS", "moss://app").split(",") if v.strip())
if any(origin in {"*", "null", "file://"} for origin in ALLOWED_ORIGINS):
    raise RuntimeError("MOSS_ALLOWED_ORIGINS 必须为明确的应用来源")

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SOUL = REPO_ROOT / "assets" / "moss" / "SOUL.md"
SOUL_PATH = Path(os.environ.get("MOSS_SOUL", DEFAULT_SOUL)).expanduser()
DATA_DIR = Path(os.environ.get("MOSS_DATA", MOSS_HOME / "data")).expanduser()
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "moss.db"
RUN_LOG_PATH = Path(os.environ.get("MOSS_RUN_LOG", MOSS_HOME / "logs/runs.jsonl")).expanduser()
EVENT_LOG_PATH = Path(os.environ.get("MOSS_EVENT_LOG", MOSS_HOME / "logs/events.jsonl")).expanduser()

MAX_SECONDS = max(45, int(os.environ.get("MOSS_MAX_SECONDS", "300")))
MAX_TOOL_ROUNDS = int(os.environ.get("MOSS_MAX_TOOL_ROUNDS", "28"))
TOOL_TIMEOUT = int(os.environ.get("MOSS_TOOL_TIMEOUT", "120"))
MAX_CONCURRENT_RUNS = int(os.environ.get("MOSS_MAX_RUNS", "4"))
PROXY_URL = _first_env("MOSS_PROXY_URL", "CHASSIS_PROXY_URL")

CODEX_WORKSPACE = Path(os.environ.get("MOSS_CODEX_WORKSPACE", Path.home() / "Documents" / "Codex")).expanduser()
CODEX_WORKSPACE.mkdir(parents=True, exist_ok=True)
CODEX_MODEL = os.environ.get("MOSS_CODEX_MODEL", "gpt-5.6-sol").strip()

LOOP_PROVIDERS = {
    p.strip() for p in os.environ.get("MOSS_LOOP_PROVIDERS", "auto,default,flagship,codex-harness,advanced,fast,kimi-coding").split(",")
    if p.strip()
}

_FLAGSHIP = {
    "label": "旗舰 GPT-5.6", "style": "openai-codex", "base": "https://chatgpt.com/backend-api/codex",
    "model": os.environ.get("MOSS_FLAGSHIP_MODEL", "gpt-5.6-sol"), "max_tokens": 8192, "auth": "flagship-codex",
}
_FAST = {
    "label": "极速 Kimi K3", "style": "openai", "base": os.environ.get("MOSS_KIMI_BASE", "https://api.kimi.com/coding/v1"),
    "key": _first_env("KIMI_API_KEY", "KIMI_KEY"), "model": os.environ.get("MOSS_FAST_MODEL", "k3"),
    "max_tokens": 8192, "auth": "env-kimi", "extra": {"reasoning_effort": "max"},
}
PROVIDERS = {
    "auto": {"label": "智能路由", "style": "auto", "model": "smart-router", "auth": "auto"},
    "codex-harness": {"label": "Codex 实验底座", "style": "codex-app-server", "model": CODEX_MODEL, "auth": "codex-managed"},
    "default": _FLAGSHIP,
    "flagship": dict(_FLAGSHIP),
    "advanced": {
        "label": "高级 Grok 4.5", "style": "openai", "base": os.environ.get("MOSS_XAI_BASE", "https://api.x.ai/v1"),
        "model": os.environ.get("MOSS_ADVANCED_MODEL", "grok-4.5"), "max_tokens": 8192, "auth": "advanced-xai", "key": "",
    },
    "fast": _FAST,
    "kimi-coding": dict(_FAST),
}

TAVILY_KEY = _first_env("TAVILY_API_KEY")
PUBLIC_TIMEOUT_ERROR = "这次处理超时了，请再试一次。"
PUBLIC_ENGINE_ERROR = "引擎暂时不可用，请检查模型凭证后重试。"
