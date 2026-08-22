"""薄 agent loop:一次 run 的完整执行。

事件协议:run/status/thinking/text/error/done
"""

from __future__ import annotations

import asyncio
import time
import uuid

import httpx

import promptkit
from providers import ProviderError, stream_turn
from runlog import append_run_log
from settings import MAX_SECONDS, MAX_TOOL_ROUNDS, PROVIDERS, TOOL_TIMEOUT
from tools import ToolError, tools_for_intent


def utc_now():
    import datetime

    return datetime.datetime.now(datetime.timezone.utc).isoformat()


class Heartbeat:
    def __init__(self, emit):
        self._emit = emit
        self._last = time.monotonic()
        self._task = None

    def touch(self):
        self._last = time.monotonic()

    async def _run(self):
        while True:
            await asyncio.sleep(2)
            if time.monotonic() - self._last >= 12:
                self._last = time.monotonic()
                await self._emit({"type": "status", "text": "正在整理关键信息…"})

    def start(self):
        self._task = asyncio.create_task(self._run())

    def stop(self):
        if self._task:
            self._task.cancel()


async def run_loop(client: httpx.AsyncClient, body: dict, emit) -> None:
    started_at = utc_now()
    t0 = time.monotonic()
    deadline = t0 + MAX_SECONDS
    request_id = str((body.get("metadata") or {}).get("requestId") or uuid.uuid4())
    session_id = str(body.get("sessionId") or "")
    model_spec = body.get("model") if isinstance(body.get("model"), dict) else {}
    provider_key = str(model_spec.get("provider") or "") or "default"
    cfg = PROVIDERS.get(provider_key) or PROVIDERS["default"]

    metrics = {"first_text_ms": None, "tool_calls": 0, "last_status": ""}
    run_log = {
        "request_id": request_id,
        "session_id": session_id,
        "started_at": started_at,
        "model": cfg["model"],
        "provider": provider_key,
        "worker": "loop",
    }

    heartbeat = Heartbeat(emit)

    async def send(event):
        heartbeat.touch()
        await emit(event)

    async def on_thinking(text):
        await send({"type": "thinking", "text": text})

    output_parts = []

    async def on_text(text):
        if metrics["first_text_ms"] is None:
            metrics["first_text_ms"] = int((time.monotonic() - t0) * 1000)
        output_parts.append(text)
        await send({"type": "text", "text": text})

    def remaining():
        return deadline - time.monotonic()

    try:
        await send({"type": "run", "text": "started", "meta": {"requestId": request_id}})
        await send({"type": "status", "text": "正在理解你的意图…"})
        heartbeat.start()

        system = promptkit.system_prompt()
        tool_specs, dispatch = await tools_for_intent("normal")
        user_text = ""
        raw_messages = body.get("messages") if isinstance(body.get("messages"), list) else []
        for m in reversed(raw_messages):
            if isinstance(m, dict) and m.get("role") == "user" and str(m.get("content") or "").strip():
                user_text = str(m["content"]).strip()
                break
        if not user_text:
            raise ProviderError("empty user message")
        messages = promptkit.build_messages(session_id, user_text) if session_id else [
            {"role": "user", "content": user_text}
        ]

        empty_retries = 1
        for _round in range(MAX_TOOL_ROUNDS + 1):
            if remaining() <= 5:
                raise TimeoutError(f"run exceeded {MAX_SECONDS}s")
            turn = await asyncio.wait_for(
                stream_turn(client, cfg, system, messages, tool_specs, on_thinking, on_text),
                timeout=max(5.0, remaining()),
            )
            if not turn.tool_calls:
                if not turn.text.strip() and not output_parts and empty_retries > 0 and remaining() > 10:
                    empty_retries -= 1
                    continue
                break
            messages.append(
                {"role": "assistant", "content": turn.text, "tool_calls": turn.tool_calls}
            )
            for call in turn.tool_calls:
                metrics["tool_calls"] += 1
                status = promptkit.tool_status(call["name"])
                if status != metrics["last_status"]:
                    metrics["last_status"] = status
                    await send({"type": "status", "text": status})
                await send(
                    {
                        "type": "tool",
                        "name": call["name"],
                        "text": "running",
                        "args": call.get("arguments") or {},
                    }
                )
                runner = dispatch.get(call["name"])
                if runner is None:
                    result_text = f"错误:工具 {call['name']} 不存在。可用工具:{', '.join(dispatch)}"
                else:
                    try:
                        result_text = await asyncio.wait_for(
                            runner(call["arguments"] or {}),
                            timeout=min(TOOL_TIMEOUT, max(5.0, remaining())),
                        )
                    except (ToolError, asyncio.TimeoutError) as exc:
                        result_text = (
                            f"错误:{exc if isinstance(exc, ToolError) else '工具执行超时'}。"
                            "请如实告知用户这部分数据暂不可得,不要编造。"
                        )
                await send(
                    {
                        "type": "tool",
                        "name": call["name"],
                        "text": "done",
                        "preview": str(result_text)[:240],
                    }
                )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "name": call["name"],
                        "content": str(result_text)[:30000],
                    }
                )

        if not "".join(output_parts).strip():
            if remaining() <= 8:
                raise TimeoutError(f"run exceeded {MAX_SECONDS}s")
            messages.append(
                {
                    "role": "user",
                    "content": "请基于以上已获得的信息,直接给出最终回答;不要再调用任何工具。",
                }
            )
            await asyncio.wait_for(
                stream_turn(client, cfg, system, messages, [], on_thinking, on_text),
                timeout=max(5.0, remaining()),
            )
            if not "".join(output_parts).strip():
                raise ProviderError(f"{cfg['model']} returned empty output")

        duration_ms = int((time.monotonic() - t0) * 1000)
        await send(
            {
                "type": "done",
                "text": "",
                "meta": {
                    "requestId": request_id,
                    "durationMs": duration_ms,
                    "firstTextMs": metrics["first_text_ms"],
                    "toolCalls": metrics["tool_calls"],
                },
            }
        )
        run_log.update(
            {
                "status": "ok",
                "duration_ms": duration_ms,
                "first_text_ms": metrics["first_text_ms"],
                "tool_calls": metrics["tool_calls"],
            }
        )
    except Exception as exc:
        run_log.update(
            {
                "status": "timeout" if isinstance(exc, (TimeoutError, asyncio.TimeoutError)) else "error",
                "duration_ms": int((time.monotonic() - t0) * 1000),
                "first_text_ms": metrics["first_text_ms"],
                "tool_calls": metrics["tool_calls"],
                "error": str(exc)[:300],
            }
        )
        raise
    finally:
        heartbeat.stop()
        append_run_log(run_log)


__all__ = ["run_loop", "ProviderError"]
