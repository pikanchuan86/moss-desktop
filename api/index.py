"""Vercel Python ASGI entry point for 丁元英 (Ding Yuanying) Cloud Agent."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from urllib.parse import parse_qsl, urlencode

os.environ.setdefault("VERCEL", "1")
ROOT = Path(__file__).resolve().parents[1]
CHASSIS = ROOT / "services" / "chassis"
if str(CHASSIS) not in sys.path:
    sys.path.insert(0, str(CHASSIS))

from app import app as _fastapi_app  # noqa: E402


class _VercelPathRestore:
    """Restore original /api/... path when Vercel rewrites to /api/index.py?__vpath=..."""

    def __init__(self, asgi_app):
        self._app = asgi_app

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http":
            raw_qs = (scope.get("query_string") or b"").decode("latin-1")
            pairs = parse_qsl(raw_qs, keep_blank_values=True)
            vpath = ""
            kept = []
            for k, v in pairs:
                if k == "__vpath" and not vpath:
                    vpath = v
                else:
                    kept.append((k, v))
            if vpath:
                fixed = vpath if vpath.startswith("/") else f"/{vpath}"
                scope = dict(scope)
                scope["path"] = fixed
                scope["raw_path"] = fixed.encode("utf-8")
                scope["query_string"] = urlencode(kept, doseq=True).encode("latin-1")
        await self._app(scope, receive, send)


app = _VercelPathRestore(_fastapi_app)
