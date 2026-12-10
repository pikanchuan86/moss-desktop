"""丁元英云端市场大师 Agent 服务：多用户认证、战略对话、情报管线、知识库/竞品与 Web/Vercel 托管。"""

from __future__ import annotations

import asyncio
import hmac
import json
import sqlite3
import time
import uuid
from contextlib import suppress
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse

import settings
from auth import hash_password, issue_token, verify_password, verify_token
from config_store import delete_custom_provider, load_config, public_config, read_soul_text, save_config, save_soul_text, upsert_custom_provider
from intel_pipeline import format_morning_brief, ingest_single_intel, run_intel_pipeline
from loop import run_loop
from providers import ProviderError, all_providers, provider_ready
from run_control import CURRENT_RUN, RunControl
from safety_gate import run_safety_gate
from scheduler import compute_next_run, execute_schedule, start_scheduler, stop_scheduler
from skills import discover_skills
from store import (
    add_message, create_inbox_item, create_knowledge, create_run, create_schedule, create_session,
    create_source, create_user, delete_competitor, delete_inbox_item, delete_knowledge, delete_memory,
    delete_schedule, delete_session, delete_source, finish_run, get_run, get_session, get_user,
    get_user_by_email, init_db, list_competitors, list_inbox, list_intel_insights, list_knowledge,
    list_memory, list_messages, list_schedules, list_sessions, list_sources, list_users,
    mark_inbox_read, pop_trailing_assistants, session_message_counts, update_intel_review,
    update_knowledge, update_schedule, update_session, update_source, update_user_role,
    upsert_competitor, upsert_memory, user_count,
)

class _BridgeSecretMiddleware:
    """当配置了 DING_BRIDGE_SECRET 时，仅允许携带匹配密钥的网关（如 Vercel）访问。"""

    def __init__(self, asgi_app):
        self._app = asgi_app

    async def __call__(self, scope, receive, send):
        secret = settings.BRIDGE_SECRET
        if secret and scope.get("type") == "http":
            headers = {k.lower(): v for k, v in (scope.get("headers") or [])}
            provided = headers.get(b"x-ding-bridge-secret", b"").decode("utf-8", "ignore").strip()
            if not provided or not hmac.compare_digest(provided, secret):
                resp = JSONResponse({"error": "forbidden"}, status_code=403)
                await resp(scope, receive, send)
                return
        await self._app(scope, receive, send)


app = FastAPI(title="Ding Yuanying Cloud Agent", docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(_BridgeSecretMiddleware)
if settings.ALLOWED_ORIGINS:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.ALLOWED_ORIGINS),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
        expose_headers=["X-Ding-Session-Id", "X-Ding-Run-Id"],
    )

MODEL_CLIENT = httpx.AsyncClient(trust_env=False, timeout=httpx.Timeout(connect=10.0, read=180.0, write=30.0, pool=30.0))
RUN_SEMAPHORE = asyncio.Semaphore(settings.MAX_CONCURRENT_RUNS)
ACTIVE_RUNS: dict[str, RunControl] = {}


def _err(msg: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": msg}, status_code=status)


def _extract_token(request: Request) -> str:
    auth = request.headers.get("Authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return (request.cookies.get("ding_token") or "").strip()


def _current_user(request: Request) -> dict[str, Any] | None:
    payload = verify_token(_extract_token(request))
    if not payload or not payload.get("sub"):
        return None
    return get_user(str(payload["sub"]))


def _require_editor(user: dict[str, Any]) -> bool:
    return user.get("role") in {"editor", "admin"}


async def _run_scheduled_job(sched: dict, session_id: str) -> tuple[str, str]:
    owner_id = sched["user_id"]
    if sched.get("job_type") == "intel_pipeline":
        stats = await run_intel_pipeline(MODEL_CLIENT, user_id="")
        brief = format_morning_brief()
        summary = f"扫描 {stats['sourcesChecked']} 个信息源，新增 {stats['ingested']} 条洞察（{stats['blocked']} 条待人审）。\n\n{brief}"
        return "ok", summary
    prompt = str(sched.get("prompt") or "").strip()
    provider_key = str(sched.get("provider") or "auto")
    add_message(owner_id, session_id, "user", prompt)
    providers = all_providers()
    cfg = providers.get(provider_key) or next(iter(providers.values()))
    run_id = create_run(owner_id, session_id, provider_key, cfg["model"])
    envelope = {
        "metadata": {"requestId": str(uuid.uuid4()), "protocolVersion": "dingyuanying-cloud-1.0"},
        "userId": owner_id, "sessionId": session_id, "intent": "normal", "lang": "zh",
        "model": {"model": cfg["model"], "provider": provider_key},
        "messages": [{"role": "user", "content": prompt}], "context": {"scheduled": True},
    }
    text_out: list[str] = []
    async for raw in run_ndjson(envelope, owner_id, session_id, run_id):
        with suppress(Exception):
            ev = json.loads(raw)
            if ev.get("type") == "text":
                text_out.append(str(ev.get("text") or ""))
    row = get_run(owner_id, run_id)
    status = row["status"] if row else "error"
    return status, "".join(text_out).strip() or (row.get("error") if row else "")


@app.on_event("startup")
async def _startup():
    init_db()
    if not settings.IS_VERCEL:
        start_scheduler(_run_scheduled_job)


init_db()


@app.on_event("shutdown")
async def _shutdown():
    await stop_scheduler()
    await asyncio.gather(*(cancel_control(c) for c in list(ACTIVE_RUNS.values())), return_exceptions=True)
    await MODEL_CLIENT.aclose()


# ---------------------------------------------------------------- Auth & Health


@app.get("/api/health")
@app.get("/health")
async def health(request: Request):
    user = _current_user(request)
    merged = all_providers()
    providers = {
        k: {"label": c.get("label") or k, "model": c["model"], "ready": provider_ready(c), "custom": c.get("auth") == "custom-config"}
        for k, c in merged.items()
    }
    unread = sum(1 for x in list_inbox(user["id"], 50) if x.get("unread")) if user else 0
    return {
        "ok": True, "product": "dingyuanying", "name": "丁元英", "mode": "cloud", "serverless": settings.IS_VERCEL,
        "openAccess": settings.OPEN_ACCESS, "version": "1.0.0",
        "hasUsers": any(not str(u.get("email") or "").endswith("@guest.local") for u in list_users()),
        "authenticated": bool(user), "user": user,
        "maxConcurrent": settings.MAX_CONCURRENT_RUNS, "providers": providers, "unreadInbox": unread,
    }


@app.post("/api/auth/guest")
async def auth_guest(request: Request):
    """免注册直接开聊：为每个浏览器自动签发隔离的匿名访客会话（member 权限，不可改动全局设置）。"""
    if not settings.OPEN_ACCESS:
        return _err("当前站点已关闭免注册直聊，请先登录", 403)
    existing = _current_user(request)
    if existing:
        token = _extract_token(request) or issue_token(existing)
        return {"ok": True, "user": existing, "token": token}
    gid = uuid.uuid4().hex[:10]
    email = f"guest-{gid}@guest.local"
    user = create_user(email, "我", hash_password(uuid.uuid4().hex), role="member")
    token = issue_token(user)
    resp = JSONResponse({"ok": True, "user": user, "token": token})
    is_https = settings.IS_VERCEL or request.headers.get("x-forwarded-proto", "").lower() == "https"
    resp.set_cookie("ding_token", token, httponly=True, samesite="lax", secure=is_https, max_age=30 * 24 * 3600)
    return resp


@app.post("/api/auth/register")
async def auth_register(request: Request):
    body = await request.json()
    email = str((body or {}).get("email") or "").strip().lower()
    name = str((body or {}).get("name") or "").strip()
    password = str((body or {}).get("password") or "")
    if "@" not in email or len(password) < 6:
        return _err("请输入有效邮箱，且密码至少 6 位", 400)
    role = "admin" if not any(not str(u.get("email") or "").endswith("@guest.local") for u in list_users()) else "member"
    try:
        user = create_user(email, name or email.split("@")[0], hash_password(password), role=role)
    except sqlite3.IntegrityError:
        return _err("该邮箱已注册", 409)
    token = issue_token(user)
    resp = JSONResponse({"ok": True, "user": user, "token": token})
    is_https = settings.IS_VERCEL or request.headers.get("x-forwarded-proto", "").lower() == "https"
    resp.set_cookie("ding_token", token, httponly=True, samesite="lax", secure=is_https, max_age=7 * 24 * 3600)
    return resp


@app.post("/api/auth/login")
async def auth_login(request: Request):
    body = await request.json()
    email = str((body or {}).get("email") or "").strip().lower()
    password = str((body or {}).get("password") or "")
    record = get_user_by_email(email)
    if not record or not verify_password(password, record["password_hash"]):
        return _err("邮箱或密码错误", 401)
    user = {k: record[k] for k in ("id", "email", "name", "role", "created_at", "updated_at")}
    token = issue_token(user)
    resp = JSONResponse({"ok": True, "user": user, "token": token})
    is_https = settings.IS_VERCEL or request.headers.get("x-forwarded-proto", "").lower() == "https"
    resp.set_cookie("ding_token", token, httponly=True, samesite="lax", secure=is_https, max_age=7 * 24 * 3600)
    return resp


@app.post("/api/auth/logout")
async def auth_logout():
    resp = JSONResponse({"ok": True})
    resp.delete_cookie("ding_token")
    return resp


@app.get("/api/auth/me")
async def auth_me(request: Request):
    user = _current_user(request)
    return {"user": user} if user else _err("unauthorized", 401)


@app.get("/api/users")
async def users_get(request: Request):
    user = _current_user(request)
    if not user:
        return _err("unauthorized", 401)
    if user["role"] != "admin":
        return _err("仅管理员可查看成员列表", 403)
    return {"users": list_users()}


@app.patch("/api/users/{uid}/role")
async def users_role(uid: str, request: Request):
    user = _current_user(request)
    if not user:
        return _err("unauthorized", 401)
    if user["role"] != "admin":
        return _err("仅管理员可调整角色", 403)
    body = await request.json()
    try:
        updated = update_user_role(uid, str((body or {}).get("role") or ""))
    except ValueError as exc:
        return _err(str(exc), 400)
    return {"user": updated} if updated else _err("not found", 404)


# ---------------------------------------------------------------- Sessions & Chat (strict user_id isolation)


@app.get("/api/sessions")
async def sessions_list(request: Request, limit: int = 100, q: str = "", include_archived: bool = False):
    user = _current_user(request)
    if not user:
        return _err("unauthorized", 401)
    items = list_sessions(user["id"], limit, query=q, include_archived=include_archived)
    counts = session_message_counts(user["id"], [s["id"] for s in items])
    for item in items:
        item["messageCount"] = counts.get(item["id"], 0)
    return {"sessions": items}


@app.post("/api/sessions")
async def sessions_create(request: Request):
    user = _current_user(request)
    if not user:
        return _err("unauthorized", 401)
    body = await request.json() if await request.body() else {}
    return create_session(user["id"], str((body or {}).get("title") or "新营销任务"), provider=str((body or {}).get("provider") or "auto"))


@app.get("/api/sessions/{session_id}")
async def sessions_get(session_id: str, request: Request):
    user = _current_user(request)
    if not user:
        return _err("unauthorized", 401)
    session = get_session(user["id"], session_id)
    return {"session": session, "messages": list_messages(user["id"], session_id)} if session else _err("not found", 404)


@app.patch("/api/sessions/{session_id}")
async def sessions_patch(session_id: str, request: Request):
    user = _current_user(request)
    if not user:
        return _err("unauthorized", 401)
    body = await request.json()
    updated = update_session(user["id"], session_id, **(body if isinstance(body, dict) else {}))
    return {"ok": True, "session": updated} if updated else _err("not found", 404)


@app.delete("/api/sessions/{session_id}")
async def sessions_delete(session_id: str, request: Request):
    user = _current_user(request)
    if not user:
        return _err("unauthorized", 401)
    for control in list(ACTIVE_RUNS.values()):
        if control.session_id == session_id and control.user_id == user["id"]:
            await cancel_control(control)
    return {"ok": True} if delete_session(user["id"], session_id) else _err("not found", 404)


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


@app.get("/api/runs/{run_id}")
async def run_get(run_id: str, request: Request):
    user = _current_user(request)
    if not user:
        return _err("unauthorized", 401)
    row = get_run(user["id"], run_id)
    if not row:
        return _err("not found", 404)
    control = ACTIVE_RUNS.get(run_id)
    return {**row, "status": control.status if control else row["status"]}


@app.post("/api/runs/{run_id}/cancel")
async def run_cancel(run_id: str, request: Request):
    user = _current_user(request)
    if not user:
        return _err("unauthorized", 401)
    if not get_run(user["id"], run_id):
        return _err("not found", 404)
    if (control := ACTIVE_RUNS.get(run_id)) and control.user_id == user["id"]:
        await cancel_control(control)
    row = get_run(user["id"], run_id)
    return {"ok": True, "status": row["status"] if row else "cancelled"}


@app.post("/api/runs/{run_id}/steer")
async def run_steer(run_id: str, request: Request):
    user = _current_user(request)
    if not user:
        return _err("unauthorized", 401)
    body = await request.json()
    text = str((body or {}).get("text") or "").strip()
    control = ACTIVE_RUNS.get(run_id)
    if not text:
        return _err("text required", 400)
    if not control or control.user_id != user["id"] or not control.push_steer(text):
        return _err("run not active", 409)
    return {"ok": True}


def run_ndjson(envelope: dict, user_id: str, session_id: str, run_id: str):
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
                "name": str(event.get("name") or "tool"), "state": "done",
                "args": event.get("args") or {}, "preview": str(event.get("preview") or "")[:240],
                "output": str(event.get("output") or event.get("preview") or "")[:6000],
            })
        await queue.put(json.dumps(event, ensure_ascii=False) + "\n")

    async def emit_safe(event: dict):
        with suppress(Exception):
            await queue.put(json.dumps(event, ensure_ascii=False) + "\n")

    control = RunControl(run_id, session_id, user_id, emit)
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
                await run_loop(MODEL_CLIENT, envelope, emit)
        except asyncio.CancelledError:
            status, error = "cancelled", "cancelled"
            await emit_safe({"type": "cancelled", "runId": run_id, "sessionId": session_id})
            raise
        except (TimeoutError, asyncio.TimeoutError):
            status, error = "timeout", settings.PUBLIC_TIMEOUT_ERROR
            await emit_safe({"type": "error", "text": settings.PUBLIC_TIMEOUT_ERROR})
        except ProviderError as exc:
            status, error = "error", str(exc)[:240]
            await emit_safe({"type": "error", "text": str(exc)[:240]})
        except Exception as exc:
            status, error = "error", str(exc)[:200]
            await emit_safe({"type": "error", "text": settings.PUBLIC_ENGINE_ERROR})
        finally:
            try:
                full = "".join(text_parts).strip()
                saved = (full + ("\n\n（已停止）" if status == "cancelled" else "")) if full else ("（已停止）" if status == "cancelled" else (f"（失败）{error}" if error else ""))
                if saved:
                    add_message(user_id, session_id, "assistant", saved, thinking="".join(thinking_parts), tools=list(tool_parts), citations=list(control.citations))
                finish_run(run_id, status, duration_ms=int((time.monotonic() - t0) * 1000), error=error)
            except Exception:
                status = "error"
                await emit_safe({"type": "error", "text": "任务记录保存失败。"})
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


@app.post("/api/chat")
async def chat_endpoint(request: Request):
    user = _current_user(request)
    if not user:
        return _err("unauthorized", 401)
    try:
        body = await request.json()
    except Exception as exc:
        return _err(str(exc), 400)
    if not isinstance(body, dict):
        return _err("expected object", 400)

    providers = all_providers()
    provider_key = str((body.get("model") if isinstance(body.get("model"), dict) else {}).get("provider") or "") or "auto"
    if provider_key not in providers:
        return _err(f"不支持的模型通道: {provider_key}", 400)

    session_id = str(body.get("sessionId") or "").strip()
    if session_id and not get_session(user["id"], session_id):
        return _err("session not found", 404)
    if any(c.session_id == session_id and c.user_id == user["id"] and not c.finished.is_set() for c in ACTIVE_RUNS.values()):
        return _err("该会话有任务正在执行中", 409)

    attachments = body.get("attachments") if isinstance(body.get("attachments"), list) else []
    regenerate = bool(body.get("regenerate"))
    messages = body.get("messages") if isinstance(body.get("messages"), list) else []
    user_text = next((str(m.get("content") or "").strip() for m in reversed(messages) if isinstance(m, dict) and m.get("role") == "user" and str(m.get("content") or "").strip()), "") or str(body.get("prompt") or "").strip()

    if regenerate:
        if not session_id:
            return _err("nothing to regenerate", 400)
        if not user_text:
            hist = list_messages(user["id"], session_id, limit=50)
            user_text = next((str(m.get("content") or "").strip() for m in reversed(hist) if m.get("role") == "user" and str(m.get("content") or "").strip()), "")
        if not user_text:
            return _err("nothing to regenerate", 400)
        pop_trailing_assistants(user["id"], session_id)
    else:
        if not user_text and not attachments:
            return _err("消息不能为空", 400)
        if not session_id:
            session_id = create_session(user["id"], provider=provider_key)["id"]
        add_message(user["id"], session_id, "user", user_text or "（发送了附件）", attachments=attachments)

    cfg = providers[provider_key]
    run_id = create_run(user["id"], session_id, provider_key, cfg["model"])
    envelope = {
        "metadata": {"requestId": str(uuid.uuid4()), "protocolVersion": "dingyuanying-cloud-1.0"},
        "userId": user["id"], "sessionId": session_id, "attachments": attachments, "intent": "normal", "lang": "zh",
        "model": {"model": cfg["model"], "provider": provider_key},
        "messages": [{"role": "user", "content": user_text}],
        "context": {"regenerate": regenerate},
    }
    return StreamingResponse(
        run_ndjson(envelope, user["id"], session_id, run_id),
        media_type="application/x-ndjson; charset=utf-8",
        headers={"Cache-Control": "no-cache, no-transform", "X-Ding-Session-Id": session_id, "X-Ding-Run-Id": run_id},
    )


# ---------------------------------------------------------------- Memory, Skills, Knowledge, Competitors


@app.get("/api/memory")
async def memory_get(request: Request, q: str = "", kind: str = ""):
    user = _current_user(request)
    return {"memory": list_memory(user["id"], query=q, kind=kind)} if user else _err("unauthorized", 401)


@app.post("/api/memory")
async def memory_post(request: Request):
    user = _current_user(request)
    if not user:
        return _err("unauthorized", 401)
    body = await request.json()
    content = str((body or {}).get("content") or "").strip()
    if not content:
        return _err("empty content", 400)
    return upsert_memory(user["id"], content, str((body or {}).get("kind") or "preference"))


@app.delete("/api/memory/{mid}")
async def memory_del(mid: str, request: Request):
    user = _current_user(request)
    if not user:
        return _err("unauthorized", 401)
    return {"ok": True} if delete_memory(user["id"], mid) else _err("not found", 404)


@app.get("/api/skills")
async def skills_get(request: Request):
    if not _current_user(request):
        return _err("unauthorized", 401)
    return {"skills": [{k: s[k] for k in ("name", "description", "source")} for s in discover_skills()]}


@app.get("/api/knowledge")
async def knowledge_get(request: Request, status: str = "", category: str = "", q: str = ""):
    user = _current_user(request)
    if not user:
        return _err("unauthorized", 401)
    effective_status = status if _require_editor(user) else (status or "approved")
    return {"items": list_knowledge(status=effective_status, category=category, query=q)}


@app.post("/api/knowledge")
async def knowledge_post(request: Request):
    user = _current_user(request)
    if not user:
        return _err("unauthorized", 401)
    body = await request.json()
    title = str((body or {}).get("title") or "").strip()
    content = str((body or {}).get("content") or "").strip()
    if not title or not content:
        return _err("标题和内容不能为空", 400)
    status = "approved" if _require_editor(user) else "draft"
    return create_knowledge(
        title, content,
        category=str((body or {}).get("category") or "methodology"),
        source=str((body or {}).get("source") or ""),
        tags=(body or {}).get("tags") if isinstance((body or {}).get("tags"), list) else [],
        status=status, author_id=user["id"], approved_by=user["id"] if status == "approved" else "",
    )


@app.patch("/api/knowledge/{kid}")
async def knowledge_patch(kid: str, request: Request):
    user = _current_user(request)
    if not user:
        return _err("unauthorized", 401)
    if not _require_editor(user):
        return _err("仅主编/管理员可审核或编辑知识库", 403)
    body = await request.json()
    patch = dict(body or {})
    if patch.get("status") == "approved":
        patch["approved_by"] = user["id"]
    updated = update_knowledge(kid, **patch)
    return updated if updated else _err("not found", 404)


@app.delete("/api/knowledge/{kid}")
async def knowledge_del(kid: str, request: Request):
    user = _current_user(request)
    if not user:
        return _err("unauthorized", 401)
    if not _require_editor(user):
        return _err("仅主编/管理员可删除知识库条目", 403)
    return {"ok": True} if delete_knowledge(kid) else _err("not found", 404)


@app.get("/api/competitors")
async def competitors_get(request: Request):
    if not _current_user(request):
        return _err("unauthorized", 401)
    return {"competitors": list_competitors()}


@app.post("/api/competitors")
async def competitors_post(request: Request):
    user = _current_user(request)
    if not user:
        return _err("unauthorized", 401)
    body = await request.json()
    name = str((body or {}).get("name") or "").strip()
    if not name:
        return _err("竞品名称不能为空", 400)
    return upsert_competitor(name, **(body or {}))


@app.delete("/api/competitors/{cid}")
async def competitors_del(cid: str, request: Request):
    user = _current_user(request)
    if not user:
        return _err("unauthorized", 401)
    if not _require_editor(user):
        return _err("仅主编/管理员可删除竞品档案", 403)
    return {"ok": True} if delete_competitor(cid) else _err("not found", 404)


# ---------------------------------------------------------------- Intel Pipeline, Sources, Safety Gate


@app.get("/api/sources")
async def sources_get(request: Request):
    if not _current_user(request):
        return _err("unauthorized", 401)
    return {"sources": list_sources()}


@app.post("/api/sources")
async def sources_post(request: Request):
    user = _current_user(request)
    if not user:
        return _err("unauthorized", 401)
    if not _require_editor(user):
        return _err("仅主编/管理员可维护信息源", 403)
    body = await request.json()
    name = str((body or {}).get("name") or "").strip()
    url = str((body or {}).get("url") or "").strip()
    if not name or not url:
        return _err("信息源名称和 URL 不能为空", 400)
    return create_source(name, url, kind=str((body or {}).get("kind") or "rss"), keywords=(body or {}).get("keywords") or [])


@app.patch("/api/sources/{sid}")
async def sources_patch(sid: str, request: Request):
    user = _current_user(request)
    if not user:
        return _err("unauthorized", 401)
    if not _require_editor(user):
        return _err("仅主编/管理员可修改信息源", 403)
    updated = update_source(sid, **(await request.json() or {}))
    return updated if updated else _err("not found", 404)


@app.delete("/api/sources/{sid}")
async def sources_del(sid: str, request: Request):
    user = _current_user(request)
    if not user:
        return _err("unauthorized", 401)
    if not _require_editor(user):
        return _err("仅主编/管理员可删除信息源", 403)
    return {"ok": True} if delete_source(sid) else _err("not found", 404)


@app.get("/api/intel")
async def intel_get(request: Request, review_status: str = "", severity: str = "", q: str = ""):
    user = _current_user(request)
    if not user:
        return _err("unauthorized", 401)
    effective = review_status if _require_editor(user) else (review_status or "published")
    return {"insights": list_intel_insights(review_status=effective, severity=severity, query=q)}


@app.post("/api/intel/ingest")
async def intel_ingest(request: Request):
    user = _current_user(request)
    if not user:
        return _err("unauthorized", 401)
    body = await request.json()
    title = str((body or {}).get("title") or "").strip()
    content = str((body or {}).get("content") or "").strip()
    if not title or not content:
        return _err("标题和正文不能为空", 400)
    return await ingest_single_intel(
        MODEL_CLIENT, title=title, content=content,
        url=str((body or {}).get("url") or ""), source_name=str((body or {}).get("sourceName") or "手工录入"),
    )


@app.post("/api/intel/run")
async def intel_run(request: Request):
    user = _current_user(request)
    if not user:
        return _err("unauthorized", 401)
    return await run_intel_pipeline(MODEL_CLIENT, user_id=user["id"])


@app.post("/api/intel/brief")
async def intel_brief(request: Request):
    user = _current_user(request)
    if not user:
        return _err("unauthorized", 401)
    content = format_morning_brief()
    item = create_inbox_item(user["id"], f"市场情报简报 · {time.strftime('%Y-%m-%d')}", content, kind="intel_brief")
    return {"ok": True, "item": item}


@app.patch("/api/intel/{insight_id}/review")
async def intel_review(insight_id: str, request: Request):
    user = _current_user(request)
    if not user:
        return _err("unauthorized", 401)
    if not _require_editor(user):
        return _err("仅主编/管理员可审核情报", 403)
    body = await request.json()
    try:
        updated = update_intel_review(insight_id, str((body or {}).get("reviewStatus") or ""))
    except ValueError as exc:
        return _err(str(exc), 400)
    return updated if updated else _err("not found", 404)


@app.post("/api/safety-check")
async def safety_check(request: Request):
    if not _current_user(request):
        return _err("unauthorized", 401)
    body = await request.json()
    return run_safety_gate(
        str((body or {}).get("text") or ""),
        citations=(body or {}).get("citations"),
        source_text=str((body or {}).get("sourceText") or ""),
        require_citation=bool((body or {}).get("requireCitation", False)),
    )


# ---------------------------------------------------------------- Schedules, Inbox, Settings


@app.get("/api/schedules")
async def schedules_get(request: Request):
    user = _current_user(request)
    return {"schedules": list_schedules(user["id"])} if user else _err("unauthorized", 401)


@app.post("/api/schedules")
async def schedules_post(request: Request):
    user = _current_user(request)
    if not user:
        return _err("unauthorized", 401)
    body = await request.json()
    title = str((body or {}).get("title") or "").strip()
    job_type = str((body or {}).get("jobType") or "chat").strip()
    prompt = str((body or {}).get("prompt") or ("定时运行市场情报管线并输出晨报" if job_type == "intel_pipeline" else "")).strip()
    if not title or not prompt:
        return _err("标题和指令不能为空", 400)
    interval = int((body or {}).get("intervalMinutes") or 0)
    daily = str((body or {}).get("dailyTime") or "").strip()
    return create_schedule(
        user["id"], title, prompt, job_type=job_type,
        provider=str((body or {}).get("provider") or "auto"),
        interval_minutes=interval, daily_time=daily, enabled=bool((body or {}).get("enabled", True)),
        next_run_at=compute_next_run(interval, daily),
    )


@app.patch("/api/schedules/{sid}")
async def schedules_patch(sid: str, request: Request):
    user = _current_user(request)
    if not user:
        return _err("unauthorized", 401)
    body = await request.json()
    patch = {}
    for k, dst in (("title", "title"), ("prompt", "prompt"), ("jobType", "job_type"), ("provider", "provider"), ("intervalMinutes", "interval_minutes"), ("dailyTime", "daily_time"), ("enabled", "enabled")):
        if isinstance(body, dict) and k in body:
            patch[dst] = body[k]
    if "interval_minutes" in patch or "daily_time" in patch or patch.get("enabled") is True:
        patch["next_run_at"] = compute_next_run(int(patch.get("interval_minutes") or 0), str(patch.get("daily_time") or ""))
    updated = update_schedule(sid, user["id"], **patch)
    return updated if updated else _err("not found", 404)


@app.delete("/api/schedules/{sid}")
async def schedules_del(sid: str, request: Request):
    user = _current_user(request)
    if not user:
        return _err("unauthorized", 401)
    return {"ok": True} if delete_schedule(user["id"], sid) else _err("not found", 404)


@app.post("/api/schedules/{sid}/run")
async def schedules_run(sid: str, request: Request):
    user = _current_user(request)
    if not user:
        return _err("unauthorized", 401)
    try:
        return await execute_schedule(sid, _run_scheduled_job, user_id=user["id"])
    except KeyError:
        return _err("not found", 404)


@app.get("/api/inbox")
async def inbox_get(request: Request, limit: int = 80):
    user = _current_user(request)
    if not user:
        return _err("unauthorized", 401)
    items = list_inbox(user["id"], limit)
    return {"items": items, "unread": sum(1 for x in items if x.get("unread"))}


@app.patch("/api/inbox/{iid}")
async def inbox_patch(iid: str, request: Request):
    user = _current_user(request)
    if not user:
        return _err("unauthorized", 401)
    body = await request.json()
    return {"ok": True} if mark_inbox_read(user["id"], iid, unread=bool((body or {}).get("unread", False))) else _err("not found", 404)


@app.delete("/api/inbox/{iid}")
async def inbox_del(iid: str, request: Request):
    user = _current_user(request)
    if not user:
        return _err("unauthorized", 401)
    return {"ok": True} if delete_inbox_item(user["id"], iid) else _err("not found", 404)


@app.get("/api/settings")
async def settings_get(request: Request):
    if not _current_user(request):
        return _err("unauthorized", 401)
    return {"settings": public_config()}


@app.put("/api/settings")
async def settings_put(request: Request):
    user = _current_user(request)
    if not user:
        return _err("unauthorized", 401)
    if not _require_editor(user):
        return _err("仅主编/管理员可修改全局设置", 403)
    return {"settings": public_config(save_config(await request.json() or {}))}


@app.post("/api/settings/providers")
async def settings_provider_upsert(request: Request):
    user = _current_user(request)
    if not user:
        return _err("unauthorized", 401)
    if user["role"] != "admin":
        return _err("仅管理员可配置模型 API Key", 403)
    body = await request.json()
    try:
        return {"settings": upsert_custom_provider(str((body or {}).get("id") or ""), body or {})}
    except ValueError as exc:
        return _err(str(exc), 400)


@app.delete("/api/settings/providers/{pid}")
async def settings_provider_del(pid: str, request: Request):
    user = _current_user(request)
    if not user:
        return _err("unauthorized", 401)
    if user["role"] != "admin":
        return _err("仅管理员可删除模型通道", 403)
    return {"settings": delete_custom_provider(pid)}


@app.get("/api/soul")
async def soul_get(request: Request):
    if not _current_user(request):
        return _err("unauthorized", 401)
    text, path = read_soul_text()
    return {"content": text, "path": path}


@app.put("/api/soul")
async def soul_put(request: Request):
    user = _current_user(request)
    if not user:
        return _err("unauthorized", 401)
    if not _require_editor(user):
        return _err("仅主编/管理员可编辑 SOUL", 403)
    try:
        path = save_soul_text(str((await request.json() or {}).get("content") or ""))
        return {"ok": True, "path": path}
    except ValueError as exc:
        return _err(str(exc), 400)


# ---------------------------------------------------------------- Cloud Web SPA Static Hosting


@app.get("/api/cron/intel")
@app.post("/api/cron/intel")
async def cron_intel(request: Request):
    """Vercel Cron 定时巡检入口（需配置 CRON_SECRET 并携带 Bearer 校验）。"""
    if not settings.CRON_SECRET:
        return _err("未配置 CRON_SECRET，已禁用定时触发入口", 503)
    auth_header = (request.headers.get("Authorization") or "").strip()
    if auth_header != f"Bearer {settings.CRON_SECRET}":
        return _err("unauthorized", 401)
    users = list_users()
    admin = next((u for u in users if u.get("role") == "admin"), users[0] if users else None)
    stats = await run_intel_pipeline(MODEL_CLIENT, user_id=admin["id"] if admin else "")
    return {"ok": True, "stats": stats}


@app.get("/{full_path:path}")
async def spa_serve(full_path: str):
    if full_path.startswith("api/"):
        return _err("not found", 404)
    dist = settings.WEB_DIST_DIR.resolve()
    if dist.is_dir():
        candidate = (dist / full_path).resolve()
        if full_path and str(candidate).startswith(str(dist)) and candidate.is_file():
            return FileResponse(candidate)
        index = dist / "index.html"
        if index.is_file():
            return FileResponse(index)
    return Response(content="Ding Yuanying Cloud Agent API is running. Build apps/web to serve the Web UI.\n", media_type="text/plain; charset=utf-8")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host=settings.HOST, port=settings.PORT, log_level="info", timeout_graceful_shutdown=5)
