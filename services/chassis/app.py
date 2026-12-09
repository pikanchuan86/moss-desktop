"""莫丝桌面底盘:编排层 + 极智薄 loop + Codex 底座 + 记忆/技能/工作区/值班调度。"""

from __future__ import annotations

import asyncio
import json
import secrets
import socket
import time
import uuid
from contextlib import suppress
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse

from auth_store import describe_auth_readiness
from codex_harness import account_state as codex_account_state, close_codex, codex_runtime_available, run_codex, start_chatgpt_login
from config_store import delete_custom_provider, load_config, public_config, read_soul_text, save_config, save_soul_text, upsert_custom_provider
from desktop_control import ControlError
from extensions import delete_mcp_server, discover_skills, list_mcp_servers, upsert_mcp_server, workspace_git_diff, workspace_read_file, workspace_tree
from loop import run_loop
from process_control import shutdown_processes
from providers import ProviderError, all_providers, provider_ready
from run_control import CURRENT_RUN, RunControl, clear_session_allows
from scheduler import compute_next_run, execute_schedule, start_scheduler, stop_scheduler
from settings import (
    ALLOWED_ORIGINS, INSTANCE_ID, LOOP_PROVIDERS, MAX_CONCURRENT_RUNS, MAX_SECONDS,
    PORT, PUBLIC_ENGINE_ERROR, PUBLIC_TIMEOUT_ERROR, TOKEN,
)
from store import (
    add_message, create_run, create_schedule, create_session, delete_inbox_item, delete_memory,
    delete_schedule, delete_session, finish_run, get_run, get_session, init_db, list_inbox,
    list_memory, list_messages, list_schedules, list_sessions, mark_inbox_read,
    pop_trailing_assistants, purge_empty_sessions, session_message_counts, update_memory,
    update_schedule, update_session, upsert_memory,
)

app = FastAPI(title="Moss Desktop Chassis", docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(ALLOWED_ORIGINS),
    allow_credentials=False,
    allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
    expose_headers=["X-Moss-Session-Id", "X-Moss-Run-Id"],
)


def _err(msg: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": msg}, status_code=status)


def _bearer_ok(value: str) -> bool:
    return bool(TOKEN) and secrets.compare_digest(value.encode(), f"Bearer {TOKEN}".encode())


class LocalAccessMiddleware:
    def __init__(self, app):
        self.application = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            headers = {k.decode().lower(): v.decode() for k, v in scope["headers"]}
            origin = headers.get("origin")
            if origin is not None and origin not in ALLOWED_ORIGINS:
                return await _err("origin denied", 403)(scope, receive, send)
            is_preflight = scope["method"] == "OPTIONS" and origin is not None and "access-control-request-method" in headers
            if not is_preflight and not _bearer_ok(headers.get("authorization", "")):
                return await _err("unauthorized", 401)(scope, receive, send)
        await self.application(scope, receive, send)


app.add_middleware(LocalAccessMiddleware)

MODEL_CLIENT = httpx.AsyncClient(trust_env=False, timeout=httpx.Timeout(connect=10.0, read=180.0, write=30.0, pool=30.0))
RUN_SEMAPHORE = asyncio.Semaphore(MAX_CONCURRENT_RUNS)
ACTIVE_RUNS: dict[str, RunControl] = {}


async def _run_scheduled_job(sched: dict, session_id: str) -> tuple[str, str]:
    prompt = str(sched.get("prompt") or "").strip()
    provider_key = str(sched.get("provider") or "auto")
    working_dir = str(sched.get("working_dir") or "")
    add_message(session_id, "user", prompt)
    providers = all_providers()
    cfg = providers.get(provider_key) or providers["default"]
    run_id = create_run(session_id, provider_key, cfg["model"])
    envelope = {
        "metadata": {"requestId": str(uuid.uuid4()), "protocolVersion": "moss-desktop-0.2"},
        "sessionId": session_id, "workingDir": working_dir, "permissionMode": "balanced",
        "intent": "normal", "lang": "zh", "model": {"model": cfg["model"], "provider": provider_key},
        "messages": [{"role": "user", "content": prompt}], "context": {"scheduled": True},
    }
    text_out: list[str] = []
    async for raw in run_ndjson(envelope, session_id, run_id):
        with suppress(Exception):
            ev = json.loads(raw)
            if ev.get("type") == "text":
                text_out.append(str(ev.get("text") or ""))
    row = get_run(run_id)
    status = row["status"] if row else "error"
    return status, "".join(text_out).strip() or (row.get("error") if row else "")


@app.on_event("startup")
async def _startup():
    init_db()
    start_scheduler(_run_scheduled_job)


@app.on_event("shutdown")
async def _shutdown():
    await stop_scheduler()
    await asyncio.gather(*(cancel_control(c) for c in list(ACTIVE_RUNS.values())), return_exceptions=True)
    await shutdown_processes()
    await close_codex()
    await MODEL_CLIENT.aclose()


def authorized(request: Request) -> bool:
    return _bearer_ok(request.headers.get("Authorization", ""))


@app.get("/health")
async def health():
    merged = all_providers()
    allowed_keys = set(LOOP_PROVIDERS) | set(merged.keys())
    providers = {
        key: {
            "label": cfg.get("label") or key,
            "model": cfg["model"],
            "ready": codex_runtime_available() if cfg.get("style") == "codex-app-server" else provider_ready(cfg),
            "auth": cfg.get("auth") or "",
            "custom": cfg.get("auth") == "custom-config",
        }
        for key, cfg in merged.items() if key in allowed_keys
    }
    unread = sum(1 for item in list_inbox(50) if item.get("unread"))
    return {
        "ok": True, "product": "moss", "instanceId": INSTANCE_ID, "engine": "chassis",
        "loopProviders": sorted(allowed_keys), "maxSeconds": MAX_SECONDS, "maxConcurrent": MAX_CONCURRENT_RUNS,
        "providers": providers, "auth": describe_auth_readiness(), "unreadInbox": unread,
        "defaults": {"auto": "auto", "flagship": "default", "advanced": "advanced", "fast": "fast"},
    }


@app.get("/sessions")
async def sessions(limit: int = 100, q: str = "", include_archived: bool = False):
    items = list_sessions(limit, query=q, include_archived=include_archived)
    counts = session_message_counts([s["id"] for s in items])
    for item in items:
        item["messageCount"] = counts.get(item["id"], 0)
    return {"sessions": items}


@app.post("/sessions/purge-empty")
async def sessions_purge_empty():
    return {"deleted": purge_empty_sessions()}


@app.post("/sessions")
async def sessions_create(request: Request):
    body = await request.json() if await request.body() else {}
    return create_session(
        str((body or {}).get("title") or "新对话"),
        working_dir=str((body or {}).get("workingDir") or (body or {}).get("working_dir") or ""),
        permission_mode=str((body or {}).get("permissionMode") or ""),
        provider=str((body or {}).get("provider") or ""),
    )


@app.get("/sessions/{session_id}")
async def sessions_get(session_id: str):
    session = get_session(session_id)
    return {"session": session, "messages": list_messages(session_id)} if session else _err("not found", 404)


@app.patch("/sessions/{session_id}")
async def sessions_patch(session_id: str, request: Request):
    body = await request.json()
    updated = update_session(session_id, **(body if isinstance(body, dict) else {}))
    if not updated:
        return _err("not found", 404)
    return {"ok": True, "session": updated}


@app.delete("/sessions/{session_id}")
async def sessions_delete(session_id: str):
    for control in list(ACTIVE_RUNS.values()):
        if control.session_id == session_id:
            await cancel_control(control)
    clear_session_allows(session_id)
    delete_session(session_id)
    return {"ok": True}


@app.get("/memory")
async def memory_get(limit: int = 100, q: str = "", kind: str = ""):
    return {"memory": list_memory(limit, query=q, kind=kind)}


@app.post("/memory")
async def memory_post(request: Request):
    body = await request.json()
    content = str((body or {}).get("content") or "").strip()
    if not content:
        return _err("empty content", 400)
    return upsert_memory(content, str((body or {}).get("kind") or "note"))


@app.patch("/memory/{memory_id}")
async def memory_patch(memory_id: str, request: Request):
    body = await request.json()
    updated = update_memory(memory_id, content=(body or {}).get("content"), kind=(body or {}).get("kind"))
    return updated if updated else _err("not found", 404)


@app.delete("/memory/{memory_id}")
async def memory_delete(memory_id: str):
    return {"ok": True} if delete_memory(memory_id) else _err("not found", 404)


@app.get("/settings")
async def settings_get():
    return {"settings": public_config()}


@app.put("/settings")
async def settings_put(request: Request):
    body = await request.json()
    if not isinstance(body, dict):
        return _err("expected object", 400)
    return {"settings": public_config(save_config(body))}


@app.post("/settings/providers")
async def settings_provider_upsert(request: Request):
    body = await request.json()
    try:
        return {"settings": upsert_custom_provider(str((body or {}).get("id") or ""), body or {})}
    except ValueError as exc:
        return _err(str(exc), 400)


@app.delete("/settings/providers/{provider_id}")
async def settings_provider_delete(provider_id: str):
    return {"settings": delete_custom_provider(provider_id)}


@app.get("/soul")
async def soul_get():
    text, path = read_soul_text()
    return {"content": text, "path": path}


@app.put("/soul")
async def soul_put(request: Request):
    body = await request.json()
    try:
        path = save_soul_text(str((body or {}).get("content") or ""))
        return {"ok": True, "path": path}
    except ValueError as exc:
        return _err(str(exc), 400)


@app.get("/skills")
async def skills_get(working_dir: str = ""):
    return {"skills": [{k: s[k] for k in ("name", "description", "source", "path")} for s in discover_skills(working_dir)]}


@app.get("/mcp")
async def mcp_get():
    return {"servers": list_mcp_servers()}


@app.post("/mcp")
async def mcp_post(request: Request):
    body = await request.json()
    try:
        servers = upsert_mcp_server(str((body or {}).get("name") or ""), body or {})
        await close_codex()
        return {"servers": servers}
    except ValueError as exc:
        return _err(str(exc), 400)


@app.delete("/mcp/{name}")
async def mcp_delete(name: str):
    servers = delete_mcp_server(name)
    await close_codex()
    return {"servers": servers}


@app.get("/workspace/tree")
async def ws_tree(path: str):
    try:
        return workspace_tree(path)
    except ControlError as exc:
        return _err(str(exc), 400)


@app.get("/workspace/file")
async def ws_file(path: str):
    try:
        return workspace_read_file(path)
    except ControlError as exc:
        return _err(str(exc), 400)


@app.get("/workspace/diff")
async def ws_diff(path: str):
    try:
        return await workspace_git_diff(path)
    except ControlError as exc:
        return _err(str(exc), 400)


@app.get("/schedules")
async def schedules_get():
    return {"schedules": list_schedules()}


@app.post("/schedules")
async def schedules_post(request: Request):
    body = await request.json()
    title = str((body or {}).get("title") or "").strip()
    prompt = str((body or {}).get("prompt") or "").strip()
    if not title or not prompt:
        return _err("标题和指令不能为空", 400)
    interval = int((body or {}).get("intervalMinutes") or (body or {}).get("interval_minutes") or 0)
    daily = str((body or {}).get("dailyTime") or (body or {}).get("daily_time") or "").strip()
    nxt = compute_next_run(interval, daily)
    item = create_schedule(
        title, prompt,
        provider=str((body or {}).get("provider") or "auto"),
        working_dir=str((body or {}).get("workingDir") or (body or {}).get("working_dir") or ""),
        interval_minutes=interval, daily_time=daily, enabled=bool((body or {}).get("enabled", True)), next_run_at=nxt,
    )
    return item


@app.patch("/schedules/{schedule_id}")
async def schedules_patch(schedule_id: str, request: Request):
    body = await request.json()
    patch = {}
    if isinstance(body, dict):
        for k, dst in (("title", "title"), ("prompt", "prompt"), ("provider", "provider"), ("workingDir", "working_dir"), ("intervalMinutes", "interval_minutes"), ("dailyTime", "daily_time"), ("enabled", "enabled")):
            if k in body:
                patch[dst] = body[k]
    if "interval_minutes" in patch or "daily_time" in patch or patch.get("enabled") is True:
        patch["next_run_at"] = compute_next_run(int(patch.get("interval_minutes") or 0), str(patch.get("daily_time") or ""))
    updated = update_schedule(schedule_id, **patch)
    return updated if updated else _err("not found", 404)


@app.delete("/schedules/{schedule_id}")
async def schedules_delete(schedule_id: str):
    return {"ok": True} if delete_schedule(schedule_id) else _err("not found", 404)


@app.post("/schedules/{schedule_id}/run")
async def schedules_run(schedule_id: str):
    try:
        return await execute_schedule(schedule_id, _run_scheduled_job)
    except KeyError:
        return _err("not found", 404)


@app.get("/inbox")
async def inbox_get(limit: int = 80):
    items = list_inbox(limit)
    return {"items": items, "unread": sum(1 for x in items if x.get("unread"))}


@app.patch("/inbox/{item_id}")
async def inbox_patch(item_id: str, request: Request):
    body = await request.json()
    return {"ok": True} if mark_inbox_read(item_id, unread=bool((body or {}).get("unread", False))) else _err("not found", 404)


@app.delete("/inbox/{item_id}")
async def inbox_delete(item_id: str):
    return {"ok": True} if delete_inbox_item(item_id) else _err("not found", 404)


@app.get("/codex/account")
async def codex_account():
    return await codex_account_state()


@app.post("/codex/login")
async def codex_login():
    try:
        return await start_chatgpt_login()
    except ProviderError as exc:
        return _err(str(exc), 503)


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
        return _err("not found", 404)
    control = ACTIVE_RUNS.get(run_id)
    return {**row, "status": control.status if control else row["status"]}


@app.post("/runs/{run_id}/cancel")
async def run_cancel(run_id: str):
    if not get_run(run_id):
        return _err("not found", 404)
    if control := ACTIVE_RUNS.get(run_id):
        await cancel_control(control)
    row = get_run(run_id)
    return {"ok": True, "status": row["status"] if row else "cancelled"}


@app.post("/runs/{run_id}/steer")
async def run_steer(run_id: str, request: Request):
    body = await request.json()
    text = str((body or {}).get("text") or "").strip()
    control = ACTIVE_RUNS.get(run_id)
    if not text:
        return _err("text required", 400)
    if not control or not control.push_steer(text):
        return _err("run not active", 409)
    return {"ok": True}


@app.post("/runs/{run_id}/approvals/{approval_id}")
async def run_approve(run_id: str, approval_id: str, request: Request):
    try:
        body = await request.json()
    except Exception:
        return _err("invalid JSON", 400)
    if not isinstance(body, dict) or not isinstance(body.get("approved"), bool):
        return _err("approved must be boolean", 400)
    scope = str(body.get("scope") or "once")
    control = ACTIVE_RUNS.get(run_id)
    if not control or not control.resolve(approval_id, body["approved"], scope=scope):
        return _err("approval no longer pending", 409)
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
        etype = event.get("type")
        if etype == "run":
            event["meta"] = {**(event.get("meta") or {}), "runId": run_id}
        elif etype == "text":
            text_parts.append(str(event.get("text") or ""))
        elif etype == "thinking":
            thinking_parts.append(str(event.get("text") or ""))
        elif etype == "tool" and str(event.get("text") or "") == "done":
            tool_parts.append({
                "name": str(event.get("name") or "tool"),
                "state": "done",
                "args": event.get("args") or {},
                "preview": str(event.get("preview") or "")[:240],
                "output": str(event.get("output") or event.get("preview") or "")[:6000],
            })
        await queue.put(json.dumps(event, ensure_ascii=False) + "\n")

    async def emit_safe(event: dict):
        with suppress(Exception):
            await queue.put(json.dumps(event, ensure_ascii=False) + "\n")

    wd_raw = str(envelope.get("workingDir") or "").strip()
    wd = Path(wd_raw).expanduser().resolve() if wd_raw else None
    perm = str(envelope.get("permissionMode") or "strict")
    control = RunControl(run_id, session_id, emit, working_dir=wd, permission_mode=perm)
    ACTIVE_RUNS[run_id] = control

    async def worker():
        control.worker_started = True
        status, error = "ok", ""
        context_token = CURRENT_RUN.set(control)
        try:
            if control.cancel_requested:
                raise asyncio.CancelledError
            async with RUN_SEMAPHORE:
                control.status = "running"
                provider = str((envelope.get("model") or {}).get("provider") or "default")
                if provider == "codex-harness":
                    await asyncio.wait_for(run_codex(envelope, emit), timeout=MAX_SECONDS)
                else:
                    await run_loop(MODEL_CLIENT, envelope, emit)
        except asyncio.CancelledError:
            status, error = "cancelled", "cancelled"
            await emit_safe({"type": "cancelled", "runId": run_id, "sessionId": session_id})
            raise
        except (TimeoutError, asyncio.TimeoutError):
            status, error = "timeout", PUBLIC_TIMEOUT_ERROR
            await emit_safe({"type": "error", "text": PUBLIC_TIMEOUT_ERROR})
        except ProviderError as exc:
            status, error = "error", str(exc)[:200]
            await emit_safe({"type": "error", "text": PUBLIC_ENGINE_ERROR, "meta": {"detail": error}})
        except Exception as exc:
            status, error = "error", str(exc)[:200]
            await emit_safe({"type": "error", "text": PUBLIC_ENGINE_ERROR})
        finally:
            try:
                full = "".join(text_parts).strip()
                saved = (full + ("\n\n（已停止）" if status == "cancelled" else "")) if full else ("（已停止）" if status == "cancelled" else (f"（失败）{error}" if error else ""))
                if saved:
                    add_message(session_id, "assistant", saved, thinking="".join(thinking_parts), tools=list(tool_parts))
                finish_run(run_id, status, duration_ms=int((time.monotonic() - t0) * 1000), error=error)
            except Exception:
                status = "error"
                await emit_safe({"type": "error", "text": "任务记录保存失败，请检查本机存储。"})
            finally:
                control.status = status
                control.finished.set()
                CURRENT_RUN.reset(context_token)
                await queue.put(DONE)

    control.task = asyncio.create_task(worker())

    async def stream():
        try:
            while (item := await queue.get()) is not DONE:
                yield item
        finally:
            if not control.task.done():
                import anyio
                with anyio.CancelScope(shield=True):
                    await cancel_control(control)
            ACTIVE_RUNS.pop(run_id, None)

    return stream()


def _last_user_text(messages) -> str:
    for m in reversed(messages if isinstance(messages, list) else []):
        if isinstance(m, dict) and m.get("role") == "user" and (text := str(m.get("content") or "").strip()):
            return text
    return ""


@app.post("/runs")
@app.post("/chat")
async def runs(request: Request):
    try:
        body = await request.json()
    except Exception as exc:
        return _err(str(exc), 400)
    if not isinstance(body, dict):
        return _err("expected object", 400)

    providers = all_providers()
    allowed_providers = set(LOOP_PROVIDERS) | set(providers.keys())
    provider_key = str((body.get("model") if isinstance(body.get("model"), dict) else {}).get("provider") or "") or "default"
    if provider_key not in allowed_providers:
        return _err(f"unsupported provider: {provider_key}", 400)
    session_id = str(body.get("sessionId") or "").strip()
    session_obj = get_session(session_id) if session_id else None
    if session_id and not session_obj:
        return _err("session not found", 404)
    if any(c.session_id == session_id and not c.finished.is_set() for c in ACTIVE_RUNS.values()):
        return _err("session has an active run", 409)

    attachments = body.get("attachments") if isinstance(body.get("attachments"), list) else []
    regenerate = bool(body.get("regenerate"))
    user_text = _last_user_text(body.get("messages")) or str(body.get("prompt") or "").strip()
    working_dir = str(body.get("workingDir") or (session_obj or {}).get("working_dir") or "").strip()
    permission_mode = str(body.get("permissionMode") or (session_obj or {}).get("permission_mode") or load_config().get("permissionMode") or "strict").strip()

    if regenerate:
        if not session_id:
            return _err("nothing to regenerate", 400)
        user_text = user_text or _last_user_text(list_messages(session_id, limit=50))
        if not user_text:
            return _err("nothing to regenerate", 400)
        pop_trailing_assistants(session_id)
    else:
        if not user_text and not attachments:
            return _err("empty messages", 400)
        if not session_id:
            session_obj = create_session(working_dir=working_dir, permission_mode=permission_mode, provider=provider_key)
            session_id = session_obj["id"]
        add_message(session_id, "user", user_text or "（发送了附件）", attachments=attachments)

    cfg = providers.get(provider_key) or providers["default"]
    run_id = create_run(session_id, provider_key, cfg["model"])
    envelope = {
        "metadata": {"requestId": str(uuid.uuid4()), "protocolVersion": "moss-desktop-0.2"},
        "sessionId": session_id, "workingDir": working_dir, "permissionMode": permission_mode,
        "attachments": attachments, "intent": "normal", "lang": str(body.get("lang") or "zh"),
        "model": {"model": cfg["model"], "provider": provider_key},
        "messages": [{"role": "user", "content": user_text}],
        "context": {"regenerate": regenerate},
    }
    return StreamingResponse(
        run_ndjson(envelope, session_id, run_id),
        media_type="application/x-ndjson; charset=utf-8",
        headers={"Cache-Control": "no-cache, no-transform", "X-Moss-Session-Id": session_id, "X-Moss-Run-Id": run_id},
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
    print("MOSS_READY " + json.dumps({"port": listener.getsockname()[1], "instanceId": INSTANCE_ID}), flush=True)
    server = uvicorn.Server(uvicorn.Config(app, log_level="info", timeout_graceful_shutdown=5))
    try:
        asyncio.run(server.serve(sockets=[listener]))
    finally:
        listener.close()
