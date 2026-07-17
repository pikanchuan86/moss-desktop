"""莫丝底盘配置:环境变量 + ~/.moss/.env(可回退读 ~/.hermes/.env)。"""

import os
from pathlib import Path

MOSS_HOME = Path(os.environ.get("MOSS_HOME", Path.home() / ".moss")).expanduser()
HERMES_HOME = Path(os.environ.get("HERMES_HOME", Path.home() / ".hermes")).expanduser()


def _load_env_file(path: Path) -> None:
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if key and key not in os.environ:
            os.environ[key] = value.strip().strip('"').strip("'")


MOSS_HOME.mkdir(parents=True, exist_ok=True)
(MOSS_HOME / "logs").mkdir(parents=True, exist_ok=True)
_load_env_file(MOSS_HOME / ".env")
_load_env_file(HERMES_HOME / ".env")

PORT = int(os.environ.get("MOSS_PORT", os.environ.get("CHASSIS_PORT", "8791")))
TOKEN = os.environ.get("MOSS_TOKEN", os.environ.get("HERMES_WRAPPER_TOKEN", "")).strip()
if not TOKEN:
    for candidate in (MOSS_HOME / "token", HERMES_HOME / "wrapper.token"):
        if candidate.is_file():
            TOKEN = candidate.read_text(encoding="utf-8").strip()
            break
if not TOKEN:
    TOKEN = "moss-desktop-dev"
    token_path = MOSS_HOME / "token"
    if not token_path.is_file():
        token_path.write_text(TOKEN, encoding="utf-8")

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SOUL = REPO_ROOT / "assets" / "moss" / "SOUL.md"
SOUL_PATH = Path(os.environ.get("MOSS_SOUL", DEFAULT_SOUL)).expanduser()
DATA_DIR = Path(os.environ.get("MOSS_DATA", MOSS_HOME / "data")).expanduser()
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "moss.db"

RUN_LOG_PATH = Path(os.environ.get("MOSS_RUN_LOG", MOSS_HOME / "logs/runs.jsonl")).expanduser()
EVENT_LOG_PATH = Path(os.environ.get("MOSS_EVENT_LOG", MOSS_HOME / "logs/events.jsonl")).expanduser()

MAX_SECONDS = max(45, int(os.environ.get("MOSS_MAX_SECONDS", "150")))
MAX_TOOL_ROUNDS = int(os.environ.get("MOSS_MAX_TOOL_ROUNDS", "6"))
TOOL_TIMEOUT = int(os.environ.get("MOSS_TOOL_TIMEOUT", "40"))
MAX_CONCURRENT_RUNS = int(os.environ.get("MOSS_MAX_RUNS", "4"))
PROXY_URL = os.environ.get("MOSS_PROXY_URL", os.environ.get("CHASSIS_PROXY_URL", ""))

LOOP_PROVIDERS = {
    p.strip()
    for p in os.environ.get(
        "MOSS_LOOP_PROVIDERS",
        "default,custom:deepseek-ark,kimi-coding",
    ).split(",")
    if p.strip()
}


def _first_env(*names: str) -> str:
    for name in names:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return ""


PROVIDERS = {
    "default": {
        "style": "openai",
        "base": os.environ.get("MOSS_STEP_BASE", "https://api.stepfun.com/v1"),
        "key": _first_env("STEP_KEY"),
        "model": os.environ.get("MOSS_DEFAULT_MODEL", "step-3.5-flash"),
        "max_tokens": 4096,
    },
    "custom:deepseek-ark": {
        "style": "anthropic",
        "base": os.environ.get("MOSS_ARK_BASE", "https://ark.cn-beijing.volces.com/api/coding"),
        "key": _first_env("DEEPSEEK_KEY"),
        "model": os.environ.get("MOSS_DEEPSEEK_MODEL", "deepseek-v4-pro"),
        "max_tokens": 8192,
    },
    "kimi-coding": {
        "style": "anthropic",
        "base": os.environ.get("MOSS_KIMI_BASE", "https://api.kimi.com/coding"),
        "key": _first_env("KIMI_API_KEY", "KIMI_KEY"),
        "model": os.environ.get("MOSS_KIMI_MODEL", "kimi-for-coding"),
        "max_tokens": 8192,
    },
}

TAVILY_KEY = _first_env("TAVILY_API_KEY")

PUBLIC_TIMEOUT_ERROR = "这次处理超时了，请再试一次。"
PUBLIC_ENGINE_ERROR = "引擎暂时不可用，请检查 API Key 后重试。"
