"""莫丝桌面底盘:编排层 + 薄 loop + SQLite 状态。"""

from __future__ import annotations

import asyncio
import json
import time
import uuid

import httpx
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse

from loop import run_loop
from providers import ProviderError
from settings import (
    LOOP_PROVIDERS,
    MAX_CONCURRENT_RUNS,
    MAX_SECONDS,
    PORT,
    PROVIDERS,
    PUBLIC_ENGINE_ERROR,
    PUBLIC_TIMEOUT_ERROR,
    TOKEN,
)
from store import (
    add_message,
    create_run,
    create_session,
    delete_session,
    finish_run,
    get_session,
    init_db,
    list_memory,
    list_messages,
    list_sessions,
    rename_session,
    upsert_memory,
)

app = FastAPI(title="Moss Desktop Chassis", docs_url="/docs", redoc_url=None)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

MODEL_CLIENT = httpx.AsyncClient(
    trust_env=False,
    timeout=httpx.Timeout(connect=10.0, read=180.0, write=30.0, pool=30.0),
)
RUN_SEMAPHORE = asyncio.Semaphore(MAX_CONCURRENT_RUNS)


@app.on_event("startup")
async def _startup():
    init_db()


def authorized(request: Request) -> bool:
    return bool(TOKEN) and request.headers.get("Authorization", "") == f"Bearer {TOKEN}"


@app.get("/health")
async def health():
    return {
        "ok": True,
        "product": "moss",
        "engine": "chassis",
        "loopProviders": sorted(LOOP_PROVIDERS),
        "maxSeconds": MAX_SECONDS,
        "providers": {
            key: {"model": cfg["model"], "ready": bool(cfg.get("key"))}
            for key, cfg in PROVIDERS.items()
            if key in LOOP_PROVIDERS
        },
    }


@app.get("/sessions")
async def sessions(request: Request, limit: int = 50):
    if not authorized(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    return {"sessions": list_sessions(limit)}


@app.post("/sessions")
async def sessions_create(request: Request):
    if not authorized(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    body = await request.json()
    title = str((body or {}).get("title") or "新对话")
    return create_session(title)


@app.get("/sessions/{session_id}")
async def sessions_get(session_id: str, request: Request):
    if not authorized(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    session = get_session(session_id)
    if not session:
        return JSONResponse({"error": "not found"}, status_code=404)
    return {"session": session, "messages": list_messages(session_id)}


@app.patch("/sessions/{session_id}")
async def sessions_patch(session_id: str, request: Request):
    if not authorized(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    body = await request.json()
    rename_session(session_id, str((body or {}).get("title") or "新对话"))
    return {"ok": True}


@app.delete("/sessions/{session_id}")
async def sessions_delete(session_id: str, request: Request):
    if not authorized(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    delete_session(session_id)
    return {"ok": True}


@app.get("/memory")
async def memory_get(request: Request, limit: int = 50):
    if not authorized(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    return {"memory": list_memory(limit)}


@app.post("/memory")
async def memory_post(request: Request):
    if not authorized(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    body = await request.json()
    content = str((body or {}).get("content") or "").strip()
    if not content:
        return JSONResponse({"error": "empty content"}, status_code=400)
    return upsert_memory(content, str((body or {}).get("kind") or "note"))


async def run_ndjson(envelope: dict, session_id: str, run_id: str):
    queue: asyncio.Queue = asyncio.Queue()
    DONE = object()
    text_parts: list[str] = []
    thinking_parts: list[str] = []
    t0 = time.monotonic()

    async def emit(event: dict):
        etype = event.get("type")
        if etype == "text":
            text_parts.append(str(event.get("text") or ""))
        elif etype == "thinking":
            thinking_parts.append(str(event.get("text") or ""))
        await queue.put(json.dumps(event, ensure_ascii=False) + "\n")

    async def emit_safe(event: dict):
        try:
            await queue.put(json.dumps(event, ensure_ascii=False) + "\n")
        except Exception:
            pass

    async def worker():
        status = "ok"
        error = ""
        try:
            async with RUN_SEMAPHORE:
                await run_loop(MODEL_CLIENT, envelope, emit)
        except (TimeoutError, asyncio.TimeoutError):
            status = "timeout"
            error = PUBLIC_TIMEOUT_ERROR
            await emit_safe({"type": "error", "text": PUBLIC_TIMEOUT_ERROR})
        except ProviderError as exc:
            status = "error"
            error = str(exc)[:200]
            await emit_safe(
                {
                    "type": "error",
                    "text": PUBLIC_ENGINE_ERROR,
                    "meta": {"detail": error},
                }
            )
        except Exception as exc:
            status = "error"
            error = str(exc)[:200]
            await emit_safe({"type": "error", "text": PUBLIC_ENGINE_ERROR})
        finally:
            full = "".join(text_parts).strip()
            thinking = "".join(thinking_parts)
            if full:
                add_message(session_id, "assistant", full, thinking=thinking)
            finish_run(run_id, status, duration_ms=int((time.monotonic() - t0) * 1000), error=error)
            await queue.put(DONE)

    task = asyncio.create_task(worker())
    try:
        while True:
            item = await queue.get()
            if item is DONE:
                break
            yield item
    finally:
        task.cancel()


@app.post("/runs")
@app.post("/chat")
async def runs(request: Request):
    if not authorized(request):
        return Response(status_code=401)
    try:
        body = await request.json()
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)

    session_id = str(body.get("sessionId") or "").strip()
    if not session_id or not get_session(session_id):
        session_id = create_session()["id"]

    user_text = ""
    messages = body.get("messages") if isinstance(body.get("messages"), list) else []
    if messages:
        for m in reversed(messages):
            if isinstance(m, dict) and m.get("role") == "user":
                user_text = str(m.get("content") or "").strip()
                break
    if not user_text:
        user_text = str(body.get("prompt") or "").strip()
    if not user_text:
        return JSONResponse({"error": "empty messages"}, status_code=400)

    add_message(session_id, "user", user_text)

    model_spec = body.get("model") if isinstance(body.get("model"), dict) else {}
    provider_key = str(model_spec.get("provider") or "") or "default"
    if provider_key not in LOOP_PROVIDERS:
        return JSONResponse(
            {
                "error": f"unsupported provider: {provider_key}",
                "supported": sorted(LOOP_PROVIDERS),
            },
            status_code=400,
        )
    cfg = PROVIDERS.get(provider_key) or PROVIDERS["default"]
    run_id = create_run(session_id, provider_key, cfg["model"])

    envelope = {
        "metadata": {"requestId": str(uuid.uuid4()), "protocolVersion": "moss-desktop-0.1"},
        "sessionId": session_id,
        "intent": "normal",
        "lang": str(body.get("lang") or "zh"),
        "model": {"model": cfg["model"], "provider": provider_key},
        "messages": [{"role": "user", "content": user_text}],
        "context": {},
    }

    return StreamingResponse(
        run_ndjson(envelope, session_id, run_id),
        media_type="application/x-ndjson; charset=utf-8",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Moss-Session-Id": session_id,
            "X-Moss-Run-Id": run_id,
        },
    )


@app.get("/")
async def root():
    return Response(content="moss chassis ok\n", media_type="text/plain; charset=utf-8")


if __name__ == "__main__":
    import uvicorn

    init_db()
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="info")
