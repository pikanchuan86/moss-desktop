"""Run Ding Yuanying Cloud Agent backend tests in an isolated temp home."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]

with tempfile.TemporaryDirectory(prefix="dingyuanying-tests-") as temporary:
    home = Path(temporary)
    env = dict(os.environ)
    env.update({
        "DING_HOME": str(home),
        "DING_DATA": str(home / "data"),
        "DING_SECRET_KEY": "isolated-dingyuanying-test-secret-key-0123456789",
        "DING_ALLOWED_ORIGINS": "",
        "DING_HOST": "127.0.0.1",
        "DING_PORT": "0",
        "CRON_SECRET": "test-cron-secret",
        "DING_BRIDGE_SECRET": "",
        "VERCEL": "",
        "VERCEL_ENV": "",
        "OPENAI_API_KEY": "",
        "ANTHROPIC_API_KEY": "",
        "DASHSCOPE_API_KEY": "",
        "QWEN_API_KEY": "",
        "DEEPSEEK_API_KEY": "",
        "DEEPSEEK_KEY": "",
        "KIMI_API_KEY": "",
        "KIMI_KEY": "",
        "TAVILY_API_KEY": "",
        "DING_PROXY_URL": "",
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    result = subprocess.run(
        [sys.executable, "-B", "-m", "unittest", "discover", "-s", "services/chassis/tests", "-v"],
        cwd=ROOT,
        env=env,
    )
    raise SystemExit(result.returncode)
