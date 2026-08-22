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
from auth_store import describe_auth_readiness
from codex_harness import (
    account_state as codex_account_state,
    close_codex,
    codex_runtime_available,
    run_codex,
    start_chatgpt_login,
)
from providers import ProviderError, provider_ready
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
    pop_trailing_assistants,
    purge_empty_sessions,
    rename_session,
    session_message_counts,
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


@app.on_event("shutdown")
async def _shutdown():
    await close_codex()


def authorized(request: Request) -> bool:
    return bool(TOKEN) and request.headers.get("Authorization", "") == f"Bearer {TOKEN}"


@app.get("/health")
async def health():
    auth = describe_auth_readiness()
    providers = {}
    for key, cfg in PROVIDERS.items():
        if key not in LOOP_PROVIDERS:
            continue
        providers[key] = {
            "label": cfg.get("label") or key,
            "model": cfg["model"],
            "ready": (
                codex_runtime_available()
                if cfg.get("style") == "codex-app-server"
                else provider_ready(cfg)
            ),
            "auth": cfg.get("auth") or "",
        }
    return {
        "ok": True,
        "product": "moss",
        "engine": "chassis",
        "loopProviders": sorted(LOOP_PROVIDERS),
        "maxSeconds": MAX_SECONDS,
        "providers": providers,
        "auth": auth,
        "defaults": {
            "auto": "default",
            "flagship": "default",
            "advanced": "advanced",
            "fast": "fast",
        },
    }


@app.get("/sessions")
async def sessions(request: Request, limit: int = 50):
    if not authorized(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    items = list_sessions(limit)
    counts = session_message_counts([s["id"] for s in items])
    for item in items:
        item["messageCount"] = counts.get(item["id"], 0)
    return {"sessions": items}


@app.post("/sessions/purge-empty")
async def sessions_purge_empty(request: Request):
    if not authorized(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    return {"deleted": purge_empty_sessions()}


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


@app.get("/codex/account")
async def codex_account(request: Request):
    if not authorized(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    return await codex_account_state()


@app.post("/codex/login")
async def codex_login(request: Request):
    if not authorized(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    try:
        return await start_chatgpt_login()
    except ProviderError as exc:
        return JSONResponse({"error": str(exc)}, status_code=503)


async def run_ndjson(envelope: dict, session_id: str, run_id: str):
    queue: asyncio.Queue = asyncio.Queue()
    DONE = object()
    text_parts: list[str] = []
    thinking_parts: list[str] = []
    tool_parts: list[dict] = []
    t0 = time.monotonic()

    async def emit(event: dict):
        etype = event.get("type")
        if etype == "text":
            text_parts.append(str(event.get("text") or ""))
        elif etype == "thinking":
            thinking_parts.append(str(event.get("text") or ""))
        elif etype == "tool" and str(event.get("text") or "") == "done":
            tool_parts.append(
                {
                    "name": str(event.get("name") or "tool"),
                    "state": "done",
                    "preview": str(event.get("preview") or "")[:240],
                }
            )
        await queue.put(json.dumps(event, ensure_ascii=False) + "\n")

    async def emit_safe(event: dict):
        try:
            await queue.put(json.dumps(event, ensure_ascii=False) + "\n")
        except Exception:
            pass

    def _save_assistant(content: str) -> None:
        add_message(
            session_id,
            "assistant",
            content,
            thinking="".join(thinking_parts),
            tools=list(tool_parts),
        )

    async def worker():
        status = "ok"
        error = ""
        try:
            async with RUN_SEMAPHORE:
                provider = str((envelope.get("model") or {}).get("provider") or "default")
                if provider == "codex-harness":
                    await asyncio.wait_for(
                        run_codex(envelope, emit),
                        timeout=MAX_SECONDS,
                    )
                else:
                    await run_loop(MODEL_CLIENT, envelope, emit)
        except asyncio.CancelledError:
            status = "cancelled"
            error = "cancelled"
            raise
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
            if full:
                suffix = "\n\n（已停止）" if status == "cancelled" else ""
                _save_assistant(full + suffix)
            elif status == "cancelled":
                _save_assistant("（已停止）")
            elif error and status != "cancelled":
                _save_assistant(f"（失败）{error}")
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
        if not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass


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

    regenerate = bool(body.get("regenerate"))
    user_text = ""
    messages = body.get("messages") if isinstance(body.get("messages"), list) else []
    if messages:
        for m in reversed(messages):
            if isinstance(m, dict) and m.get("role") == "user":
                user_text = str(m.get("content") or "").strip()
                break
    if not user_text:
        user_text = str(body.get("prompt") or "").strip()

    if regenerate:
        pop_trailing_assistants(session_id)
        if not user_text:
            history = list_messages(session_id, limit=50)
            for m in reversed(history):
                if m.get("role") == "user" and str(m.get("content") or "").strip():
                    user_text = str(m["content"]).strip()
                    break
        if not user_text:
            return JSONResponse({"error": "nothing to regenerate"}, status_code=400)
    else:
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
        "context": {"regenerate": regenerate},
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
