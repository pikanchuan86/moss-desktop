"""Run chassis regressions without loading or changing the installed MOSS home."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]

with tempfile.TemporaryDirectory(prefix="moss-tests-") as temporary:
    home = Path(temporary)
    env = dict(os.environ)
    env.update({
        "MOSS_HOME": str(home),
        "MOSS_DATA": str(home / "data"),
        "HERMES_HOME": str(home / "empty-hermes"),
        "MOSS_CODEX_WORKSPACE": str(home / "workspace"),
        "MOSS_TOKEN": "isolated-regression-token",
        "MOSS_INSTANCE_ID": "isolated-regression-instance",
        "MOSS_ALLOWED_ORIGINS": "moss://app",
        "MOSS_PORT": "0",
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    result = subprocess.run(
        [sys.executable, "-B", "-m", "unittest", "discover", "-s", "services/chassis/tests", "-v"],
        cwd=ROOT,
        env=env,
    )
    raise SystemExit(result.returncode)
