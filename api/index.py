"""Vercel Python FastAPI entry point for 丁元英 (Ding Yuanying) Cloud Agent.

Supports two modes automatically:
1. Upstream Tunnel Bridge Mode (when DING_UPSTREAM_URL is set):
   Stream-proxies /api/* and /health to the user's persistent local backend
   (with strict X-Ding-Bridge-Secret header), enabling zero-cost local oMLX
   qwen4-35b-a3b inference + persistent SQLite storage behind dingyuanying.vercel.app.
2. Standalone Serverless Mode (when DING_UPSTREAM_URL is empty):
   Mounts the FastAPI app directly inside Vercel Serverless with /tmp storage.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from urllib.parse import parse_qsl, urlencode

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

os.environ.setdefault("VERCEL", "1")
ROOT = Path(__file__).resolve().parents[1]
CHASSIS = ROOT / "services" / "chassis"
if str(CHASSIS) not in sys.path:
    sys.path.insert(0, str(CHASSIS))

_HOP_BY_HOP = {
    "host", "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade", "content-length", "accept-encoding",
}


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


app = FastAPI(title="Ding Yuanying Vercel Entrypoint", docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(_VercelPathRestore)

_UPSTREAM = os.environ.get("DING_UPSTREAM_URL", "").strip().rstrip("/")
_BRIDGE_SECRET = os.environ.get("DING_BRIDGE_SECRET", "").strip()

if _UPSTREAM:
    @app.api_route("/{full_path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"])
    async def _forward(full_path: str, request: Request):
        target_path = f"/{full_path}" if full_path else "/"
        qs = request.url.query
        target_url = f"{_UPSTREAM}{target_path}" + (f"?{qs}" if qs else "")

        fwd_headers = {
            k: v for k, v in request.headers.items()
            if k.lower() not in _HOP_BY_HOP
        }
        fwd_headers["X-Forwarded-Proto"] = "https"
        if _BRIDGE_SECRET:
            fwd_headers["X-Ding-Bridge-Secret"] = _BRIDGE_SECRET

        body = await request.body()
        client = httpx.AsyncClient(
            follow_redirects=False,
            timeout=httpx.Timeout(connect=10.0, read=180.0, write=30.0, pool=10.0),
        )
        try:
            req = client.build_request(request.method, target_url, headers=fwd_headers, content=body)
            upstream_resp = await client.send(req, stream=True)
        except Exception:
            await client.aclose()
            return JSONResponse({"error": "本机丁元英推理节点暂未在线，请确认 MacBook 与隧道已启动。"}, status_code=502)

        resp_headers = []
        for k, v in upstream_resp.headers.multi_items():
            kl = k.lower()
            if kl in _HOP_BY_HOP or kl == "content-encoding":
                continue
            resp_headers.append((k, v))

        async def _iter_body():
            try:
                async for chunk in upstream_resp.aiter_bytes():
                    yield chunk
            finally:
                await upstream_resp.aclose()
                await client.aclose()

        response = StreamingResponse(_iter_body(), status_code=upstream_resp.status_code)
        for k, v in resp_headers:
            response.headers.append(k, v)
        return response
else:
    from app import app as _fastapi_app  # noqa: E402
    app.mount("/", _fastapi_app)
