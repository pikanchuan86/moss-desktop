"""丁元英云端市场大师 Agent 配置（支持 Vercel Serverless 与 Docker/云主机持久化双模式）。"""

import os
import secrets
from pathlib import Path

IS_VERCEL = bool(os.environ.get("VERCEL", "").strip()) or bool(os.environ.get("VERCEL_ENV", "").strip())
_DEFAULT_HOME = Path("/tmp/dingyuanying") if IS_VERCEL else (Path.home() / ".dingyuanying")
DING_HOME = Path(os.environ.get("DING_HOME", _DEFAULT_HOME)).expanduser()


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


def _load_or_create_secret(home: Path) -> str:
    if env_secret := os.environ.get("DING_SECRET_KEY", "").strip():
        return env_secret
    secret_file = home / ".secret"
    if secret_file.is_file():
        if val := secret_file.read_text(encoding="utf-8").strip():
            return val
    token = secrets.token_hex(32)
    home.mkdir(parents=True, exist_ok=True)
    secret_file.write_text(token + "\n", encoding="utf-8")
    os.chmod(secret_file, 0o600)
    return token


DING_HOME.mkdir(parents=True, exist_ok=True)
(DING_HOME / "logs").mkdir(parents=True, exist_ok=True)
_load_env_file(DING_HOME / ".env")

HOST = os.environ.get("DING_HOST", "0.0.0.0")
PORT = int(os.environ.get("DING_PORT", "8080"))
SECRET_KEY = _load_or_create_secret(DING_HOME)
CRON_SECRET = os.environ.get("CRON_SECRET", "").strip()
BRIDGE_SECRET = os.environ.get("DING_BRIDGE_SECRET", "").strip()
OPEN_ACCESS = os.environ.get("DING_OPEN_ACCESS", "1").strip().lower() not in {"0", "false", "no", "off"}
ALLOWED_ORIGINS = tuple(
    v.strip() for v in os.environ.get("DING_ALLOWED_ORIGINS", "").split(",") if v.strip()
)

REPO_ROOT = Path(__file__).resolve().parents[2]
WEB_DIST_DIR = Path(os.environ.get("DING_WEB_DIST", REPO_ROOT / "apps" / "web" / "dist")).expanduser()
DEFAULT_SOUL = REPO_ROOT / "assets" / "dingyuanying" / "SOUL.md"
SOUL_PATH = Path(os.environ.get("DING_SOUL", DEFAULT_SOUL)).expanduser()
DATA_DIR = Path(os.environ.get("DING_DATA", DING_HOME / "data")).expanduser()
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "dingyuanying.db"
RUN_LOG_PATH = Path(os.environ.get("DING_RUN_LOG", DING_HOME / "logs/runs.jsonl")).expanduser()
EVENT_LOG_PATH = Path(os.environ.get("DING_EVENT_LOG", DING_HOME / "logs/events.jsonl")).expanduser()

MAX_SECONDS = max(45, int(os.environ.get("DING_MAX_SECONDS", "240")))
MAX_TOOL_ROUNDS = int(os.environ.get("DING_MAX_TOOL_ROUNDS", "16"))
TOOL_TIMEOUT = int(os.environ.get("DING_TOOL_TIMEOUT", "45"))
MAX_CONCURRENT_RUNS = int(os.environ.get("DING_MAX_RUNS", "8"))
PROXY_URL = _first_env("DING_PROXY_URL", "HTTPS_PROXY", "HTTP_PROXY")
TAVILY_KEY = _first_env("TAVILY_API_KEY")

PROVIDERS = {
    "auto": {"label": "智能路由 Auto", "style": "auto", "model": "smart-router", "auth": "auto"},
    "openai": {
        "label": "OpenAI GPT", "style": "openai",
        "base": os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1"),
        "key": _first_env("OPENAI_API_KEY"),
        "model": os.environ.get("OPENAI_MODEL", "gpt-4o"),
        "max_tokens": 8192, "auth": "env-openai",
    },
    "anthropic": {
        "label": "Claude", "style": "anthropic",
        "base": os.environ.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com"),
        "key": _first_env("ANTHROPIC_API_KEY"),
        "model": os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-4-5"),
        "max_tokens": 8192, "auth": "env-anthropic",
    },
    "qwen": {
        "label": os.environ.get("QWEN_LABEL", "通义千问 Qwen"), "style": "openai",
        "base": os.environ.get("QWEN_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1"),
        "key": _first_env("DASHSCOPE_API_KEY", "QWEN_API_KEY"),
        "model": os.environ.get("QWEN_MODEL", "qwen-max"),
        "max_tokens": 8192, "auth": "env-qwen",
        **(
            {"extra": {"chat_template_kwargs": {"enable_thinking": False}}}
            if os.environ.get("QWEN_ENABLE_THINKING", "").strip().lower() in {"0", "false", "no", "off"}
            else {}
        ),
    },
    "deepseek": {
        "label": "DeepSeek", "style": "openai",
        "base": os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1"),
        "key": _first_env("DEEPSEEK_API_KEY", "DEEPSEEK_KEY"),
        "model": os.environ.get("DEEPSEEK_MODEL", "deepseek-chat"),
        "max_tokens": 8192, "auth": "env-deepseek",
    },
    "kimi": {
        "label": "Kimi", "style": "openai",
        "base": os.environ.get("KIMI_BASE_URL", "https://api.moonshot.cn/v1"),
        "key": _first_env("KIMI_API_KEY", "KIMI_KEY"),
        "model": os.environ.get("KIMI_MODEL", "kimi-k2-0905-preview"),
        "max_tokens": 8192, "auth": "env-kimi",
    },
}

PUBLIC_TIMEOUT_ERROR = "本次策略推演超时，请缩小范围或重试。"
PUBLIC_ENGINE_ERROR = "模型服务暂不可用，请到「设置中心」配置有效的 API Key 后重试。"
