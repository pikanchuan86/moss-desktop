"""莫丝桌面底盘:编排层 + 薄 loop + SQLite 状态。"""

from __future__ import annotations

import asyncio
import json
import secrets
import socket
import time
import uuid
from contextlib import suppress

import httpx
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse

from loop import run_loop
from process_control import shutdown_processes
from run_control import CURRENT_RUN, RunControl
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
    ALLOWED_ORIGINS,
    INSTANCE_ID,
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
    get_run,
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

app = FastAPI(title="Moss Desktop Chassis", docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(ALLOWED_ORIGINS),
    allow_credentials=False,
    allow_methods=["GET", "POST", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
    expose_headers=["X-Moss-Session-Id", "X-Moss-Run-Id"],
)


class LocalAccessMiddleware:
    def __init__(self, app):
        self.application = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            headers = {key.decode().lower(): value.decode() for key, value in scope["headers"]}
            origin = headers.get("origin")
            if origin is not None and origin not in ALLOWED_ORIGINS:
                return await JSONResponse({"error": "origin denied"}, status_code=403)(scope, receive, send)
            is_preflight = (scope["method"] == "OPTIONS" and origin is not None
                            and "access-control-request-method" in headers)
            if not is_preflight and not secrets.compare_digest(
                headers.get("authorization", "").encode(), f"Bearer {TOKEN}".encode()
            ):
                return await JSONResponse({"error": "unauthorized"}, status_code=401)(scope, receive, send)
        await self.application(scope, receive, send)


app.add_middleware(LocalAccessMiddleware)

MODEL_CLIENT = httpx.AsyncClient(
    trust_env=False,
    timeout=httpx.Timeout(connect=10.0, read=180.0, write=30.0, pool=30.0),
)
RUN_SEMAPHORE = asyncio.Semaphore(MAX_CONCURRENT_RUNS)
ACTIVE_RUNS: dict[str, RunControl] = {}


@app.on_event("startup")
async def _startup():
    init_db()


@app.on_event("shutdown")
async def _shutdown():
    await asyncio.gather(*(cancel_control(control) for control in list(ACTIVE_RUNS.values())),
                         return_exceptions=True)
    await shutdown_processes()
    await close_codex()
    await MODEL_CLIENT.aclose()


def authorized(request: Request) -> bool:
    return bool(TOKEN) and secrets.compare_digest(
        request.headers.get("Authorization", "").encode(), f"Bearer {TOKEN}".encode()
    )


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
        "instanceId": INSTANCE_ID,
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
    for control in list(ACTIVE_RUNS.values()):
        if control.session_id == session_id:
            await cancel_control(control)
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


async def cancel_control(control: RunControl) -> None:
    if not control.cancel_requested:
        control.cancel_requested = True
        if not control.finished.is_set():
            control.status = "cancelling"
        if control.worker_started and control.task and not control.task.done():
            control.task.cancel()
    if control.task:
        with suppress(asyncio.CancelledError):
            await asyncio.shield(control.task)


@app.get("/runs/{run_id}")
async def run_get(run_id: str):
    row = get_run(run_id)
    if not row:
        return JSONResponse({"error": "not found"}, status_code=404)
    control = ACTIVE_RUNS.get(run_id)
    return {**row, "status": control.status if control else row["status"]}


@app.post("/runs/{run_id}/cancel")
async def run_cancel(run_id: str):
    row = get_run(run_id)
    if not row:
        return JSONResponse({"error": "not found"}, status_code=404)
    control = ACTIVE_RUNS.get(run_id)
    if control:
        await cancel_control(control)
    row = get_run(run_id)
    return {"ok": True, "status": row["status"] if row else "cancelled"}


@app.post("/runs/{run_id}/approvals/{approval_id}")
async def run_approve(run_id: str, approval_id: str, request: Request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "invalid JSON"}, status_code=400)
    if not isinstance(body, dict) or not isinstance(body.get("approved"), bool):
        return JSONResponse({"error": "approved must be boolean"}, status_code=400)
    control = ACTIVE_RUNS.get(run_id)
    if not control or not control.resolve(approval_id, body["approved"]):
        return JSONResponse({"error": "approval no longer pending"}, status_code=409)
    return {"ok": True}


def run_ndjson(envelope: dict, session_id: str, run_id: str):
    queue: asyncio.Queue = asyncio.Queue()
    DONE = object()
    text_parts: list[str] = []
    thinking_parts: list[str] = []
    tool_parts: list[dict] = []
    t0 = time.monotonic()

    async def emit(event: dict):
        event = {**event, "runId": run_id, "sessionId": session_id}
        if event.get("type") == "run":
            event["meta"] = {**(event.get("meta") or {}), "runId": run_id}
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

    control = RunControl(run_id, session_id, emit)
    ACTIVE_RUNS[run_id] = control

    async def worker():
        control.worker_started = True
        status = "ok"
        error = ""
        context_token = CURRENT_RUN.set(control)
        try:
            if control.cancel_requested:
                raise asyncio.CancelledError
            async with RUN_SEMAPHORE:
                control.status = "running"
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
            await emit_safe({"type": "cancelled", "runId": run_id, "sessionId": session_id})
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
            try:
                full = "".join(text_parts).strip()
                if full:
                    suffix = "\n\n（已停止）" if status == "cancelled" else ""
                    _save_assistant(full + suffix)
                elif status == "cancelled":
                    _save_assistant("（已停止）")
                elif error:
                    _save_assistant(f"（失败）{error}")
                finish_run(run_id, status, duration_ms=int((time.monotonic() - t0) * 1000), error=error)
            except Exception:
                status = "error"
                await emit_safe({"type": "error", "text": "任务记录保存失败，请检查本机存储。"})
            finally:
                control.status = status
                control.finished.set()
                CURRENT_RUN.reset(context_token)
                await queue.put(DONE)

    task = asyncio.create_task(worker())
    control.task = task
    async def stream():
        try:
            while True:
                item = await queue.get()
                if item is DONE:
                    break
                yield item
        finally:
            # Starlette 的断连取消域可能反复取消 await；shield 让进程回收独立完成。
            if not task.done():
                import anyio
                with anyio.CancelScope(shield=True):
                    await cancel_control(control)
            ACTIVE_RUNS.pop(run_id, None)

    return stream()


@app.post("/runs")
@app.post("/chat")
async def runs(request: Request):
    if not authorized(request):
        return Response(status_code=401)
    try:
        body = await request.json()
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)

    if not isinstance(body, dict):
        return JSONResponse({"error": "expected object"}, status_code=400)
    model_spec = body.get("model") if isinstance(body.get("model"), dict) else {}
    provider_key = str(model_spec.get("provider") or "") or "default"
    if provider_key not in LOOP_PROVIDERS:
        return JSONResponse({"error": f"unsupported provider: {provider_key}"}, status_code=400)
    session_id = str(body.get("sessionId") or "").strip()
    if session_id and not get_session(session_id):
        return JSONResponse({"error": "session not found"}, status_code=404)
    if any(control.session_id == session_id and not control.finished.is_set()
           for control in ACTIVE_RUNS.values()):
        return JSONResponse({"error": "session has an active run"}, status_code=409)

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
        if not session_id:
            return JSONResponse({"error": "nothing to regenerate"}, status_code=400)
        if not user_text:
            history = list_messages(session_id, limit=50)
            for m in reversed(history):
                if m.get("role") == "user" and str(m.get("content") or "").strip():
                    user_text = str(m["content"]).strip()
                    break
        if not user_text:
            return JSONResponse({"error": "nothing to regenerate"}, status_code=400)
        pop_trailing_assistants(session_id)
    else:
        if not user_text:
            return JSONResponse({"error": "empty messages"}, status_code=400)
        if not session_id:
            session_id = create_session()["id"]
        add_message(session_id, "user", user_text)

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

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", PORT))
    listener.listen(128)
    listener.setblocking(False)
    actual_port = listener.getsockname()[1]
    print("MOSS_READY " + json.dumps({"port": actual_port, "instanceId": INSTANCE_ID}), flush=True)
    config = uvicorn.Config(app, log_level="info", timeout_graceful_shutdown=5)
    server = uvicorn.Server(config)
    try:
        asyncio.run(server.serve(sockets=[listener]))
    finally:
        listener.close()
