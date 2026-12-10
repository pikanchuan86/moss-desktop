"""丁元英云端薄 agent loop：智能路由、营销技能激活、实时插话、引用溯源与记忆提炼。"""

from __future__ import annotations

import asyncio
import datetime
import time
import uuid

import httpx

import promptkit
import settings
from config_store import load_config
from memory_engine import compact_session_summary, maybe_distill_memory
from providers import ProviderError, all_providers, choose_smart_provider, stream_turn
from run_control import CURRENT_RUN
from runlog import append_run_log
from skills import resolve_slash_skill
from tools import ToolError, tools_for_intent


def utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


async def _heartbeat(emit, last_ref: list[float]) -> None:
    while True:
        await asyncio.sleep(2)
        if time.monotonic() - last_ref[0] >= 12:
            last_ref[0] = time.monotonic()
            await emit({"type": "status", "text": "正在深度研判与交叉验证…"})


async def run_loop(client: httpx.AsyncClient, body: dict, emit) -> None:
    t0 = time.monotonic()
    deadline = t0 + settings.MAX_SECONDS
    request_id = str((body.get("metadata") or {}).get("requestId") or uuid.uuid4())
    session_id = str(body.get("sessionId") or "")
    user_id = str(body.get("userId") or "")
    attachments = body.get("attachments") if isinstance(body.get("attachments"), list) else []

    raw_messages = body.get("messages") if isinstance(body.get("messages"), list) else []
    user_text = next((str(m["content"]).strip() for m in reversed(raw_messages) if isinstance(m, dict) and m.get("role") == "user" and str(m.get("content") or "").strip()), "")
    if not user_text and not attachments:
        raise ProviderError("消息内容不能为空")

    provider_key = str((body.get("model") if isinstance(body.get("model"), dict) else {}).get("provider") or "") or "auto"
    providers = all_providers()
    route_note = ""
    if provider_key == "auto":
        has_images = any(isinstance(a, dict) and a.get("kind") == "image" for a in attachments)
        provider_key, route_note = choose_smart_provider(user_text, has_images=has_images)
    cfg = providers.get(provider_key) or next(iter(providers.values()))

    metrics = {"first_text_ms": None, "tool_calls": 0, "last_status": ""}
    run_log = {"request_id": request_id, "user_id": user_id, "session_id": session_id, "started_at": utc_now(), "model": cfg["model"], "provider": provider_key}
    last_activity = [t0]
    output_parts: list[str] = []
    hb_task = None

    async def send(event: dict):
        last_activity[0] = time.monotonic()
        await emit(event)

    async def on_thinking(text: str):
        await send({"type": "thinking", "text": text})

    async def on_text(text: str):
        if metrics["first_text_ms"] is None:
            metrics["first_text_ms"] = int((time.monotonic() - t0) * 1000)
        output_parts.append(text)
        await send({"type": "text", "text": text})

    remaining = lambda: deadline - time.monotonic()

    try:
        await send({"type": "run", "text": "started", "meta": {"requestId": request_id, "provider": provider_key, "model": cfg["model"], "routeNote": route_note}})
        await send({"type": "status", "text": f"{route_note} → {cfg.get('label') or cfg['model']}…" if route_note else "丁元英正在研判任务…"})
        hb_task = asyncio.create_task(_heartbeat(emit, last_activity))

        active_skill, clean_text = resolve_slash_skill(user_text)
        if active_skill:
            await send({"type": "status", "text": f"已激活营销技能 /{active_skill['name']}…"})
        if user_id and load_config().get("autoMemory", True) and not active_skill:
            if saved_mem := maybe_distill_memory(user_id, user_text):
                await send({"type": "status", "text": f"已记住你的偏好：{saved_mem['content'][:28]}"})

        summary = promptkit.session_summary_for(user_id, session_id) if user_id and session_id else ""
        if user_id and session_id and not summary:
            summary = compact_session_summary(user_id, session_id)
        system = promptkit.system_prompt(user_id=user_id, query=clean_text, active_skill=active_skill, session_summary=summary)
        tool_specs, dispatch = await tools_for_intent("normal")
        messages = promptkit.build_messages(user_id, session_id, clean_text, attachments) if (user_id and session_id) else [{"role": "user", "content": clean_text, **({"attachments": attachments} if attachments else {})}]

        control = CURRENT_RUN.get()
        empty_retries = 1
        for _ in range(settings.MAX_TOOL_ROUNDS + 1):
            if remaining() <= 5:
                raise TimeoutError(f"run exceeded {settings.MAX_SECONDS}s")
            if control and (steers := control.drain_steers()):
                messages.append({"role": "user", "content": "【用户实时补充要求】\n" + "\n".join(steers)})
                await send({"type": "status", "text": "已吸收实时补充，继续推演…"})
            turn = await asyncio.wait_for(stream_turn(client, cfg, system, messages, tool_specs, on_thinking, on_text), timeout=max(5.0, remaining()))
            if not turn.tool_calls:
                if not turn.text.strip() and not output_parts and empty_retries > 0 and remaining() > 10:
                    empty_retries -= 1
                    continue
                if control and (steers := control.drain_steers()):
                    messages.append({"role": "assistant", "content": turn.text})
                    messages.append({"role": "user", "content": "【用户实时补充要求】\n" + "\n".join(steers)})
                    continue
                break
            messages.append({"role": "assistant", "content": turn.text, "tool_calls": turn.tool_calls})
            for call in turn.tool_calls:
                metrics["tool_calls"] += 1
                status = promptkit.tool_status(call["name"])
                if status != metrics["last_status"]:
                    metrics["last_status"] = status
                    await send({"type": "status", "text": status})
                call_args = call.get("arguments") or {}
                await send({"type": "tool", "name": call["name"], "text": "running", "args": call_args})
                runner = dispatch.get(call["name"])
                if runner is None:
                    result_text = f"错误:工具 {call['name']} 不存在。可用工具:{', '.join(dispatch)}"
                else:
                    try:
                        result_text = await asyncio.wait_for(runner(call_args), timeout=min(settings.TOOL_TIMEOUT, max(5.0, remaining())))
                    except (ToolError, asyncio.TimeoutError) as exc:
                        result_text = f"错误:{exc if isinstance(exc, ToolError) else '工具执行超时'}。请如实告知用户这部分数据暂不可得，严禁编造。"
                result_str = str(result_text)
                await send({"type": "tool", "name": call["name"], "text": "done", "args": call_args, "preview": result_str[:240], "output": result_str[:6000]})
                messages.append({"role": "tool", "tool_call_id": call["id"], "name": call["name"], "content": result_str[:30000]})

        if not "".join(output_parts).strip():
            if remaining() <= 8:
                raise TimeoutError(f"run exceeded {settings.MAX_SECONDS}s")
            messages.append({"role": "user", "content": "请基于以上已核实的信息，直接给出最终市场结论与建议动作；不要再调用工具。"})
            await asyncio.wait_for(stream_turn(client, cfg, system, messages, [], on_thinking, on_text), timeout=max(5.0, remaining()))
            if not "".join(output_parts).strip():
                raise ProviderError(f"{cfg['model']} returned empty output")

        if user_id and session_id:
            compact_session_summary(user_id, session_id)
        duration_ms = int((time.monotonic() - t0) * 1000)
        citations = control.citations if control else []
        await send({"type": "done", "text": "", "meta": {"requestId": request_id, "durationMs": duration_ms, "firstTextMs": metrics["first_text_ms"], "toolCalls": metrics["tool_calls"], "provider": provider_key, "model": cfg["model"], "citations": citations}})
        run_log.update(status="ok", duration_ms=duration_ms, first_text_ms=metrics["first_text_ms"], tool_calls=metrics["tool_calls"])
    except Exception as exc:
        run_log.update(
            status="timeout" if isinstance(exc, (TimeoutError, asyncio.TimeoutError)) else "error",
            duration_ms=int((time.monotonic() - t0) * 1000),
            first_text_ms=metrics["first_text_ms"],
            tool_calls=metrics["tool_calls"],
            error=str(exc)[:300],
        )
        raise
    finally:
        if hb_task:
            hb_task.cancel()
        append_run_log(run_log)


__all__ = ["run_loop", "ProviderError"]
