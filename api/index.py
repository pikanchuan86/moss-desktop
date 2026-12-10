"""Vercel Python ASGI entry point for 丁元英 (Ding Yuanying) Cloud Agent."""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("VERCEL", "1")
ROOT = Path(__file__).resolve().parents[1]
CHASSIS = ROOT / "services" / "chassis"
if str(CHASSIS) not in sys.path:
    sys.path.insert(0, str(CHASSIS))

from app import app  # noqa: E402, F401
