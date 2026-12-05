"""MOSS ↔ 官方 Codex App Server 适配器。

产品层仍使用 MOSS session / NDJSON 协议；本模块只负责 Codex thread、
turn 与事件映射。SDK 自带锁定版本的 app-server runtime。
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from contextlib import suppress
from pathlib import Path
from typing import Any

import promptkit
from providers import ProviderError
from settings import CODEX_MODEL, CODEX_WORKSPACE
from store import (
    delete_harness_thread,
    get_harness_thread,
    list_messages,
    upsert_harness_thread,
)

PROVIDER_KEY = "codex-harness"
_client = None
_client_lock = asyncio.Lock()
_session_locks: dict[str, asyncio.Lock] = {}
_login_tasks: set[asyncio.Task] = set()


def codex_runtime_available() -> bool:
    return bool(
        importlib.util.find_spec("openai_codex")
        and importlib.util.find_spec("codex_cli_bin")
    )


def _session_lock(session_id: str) -> asyncio.Lock:
    lock = _session_locks.get(session_id)
    if lock is None:
        lock = asyncio.Lock()
        _session_locks[session_id] = lock
    return lock


async def _codex():
    global _client
    if _client is not None:
        return _client
    async with _client_lock:
        if _client is not None:
            return _client
        if not codex_runtime_available():
            raise ProviderError(
                "Codex SDK 未安装，请重启 MOSS 让底盘按 requirements.txt 安装依赖。"
            )
        from openai_codex import AsyncCodex, CodexConfig

        mcp_entry = Path(__file__).with_name("moss_mcp.py")
        config = CodexConfig(
            config_overrides=(
                f"mcp_servers.moss.command={json.dumps(sys.executable)}",
                f"mcp_servers.moss.args={json.dumps([str(mcp_entry)])}",
            ),
            client_name="moss_desktop",
            client_title="MOSS Desktop",
        )
        candidate = AsyncCodex(config=config)
        try:
            # 仅调用公开 SDK API；它会在首次请求时惰性启动 runtime。
            await candidate.account()
        except Exception as exc:
            with suppress(Exception):
                await candidate.close()
            raise ProviderError(f"Codex App Server 启动失败: {exc}") from exc
        _client = candidate
        return _client


async def close_codex() -> None:
    global _client
    tasks = list(_login_tasks)
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    client, _client = _client, None
    if client is not None:
        with suppress(Exception):
            await client.close()


async def account_state() -> dict[str, Any]:
    if not codex_runtime_available():
        return {"ready": False, "runtime": False, "account": None}
    try:
        client = await _codex()
        response = await client.account()
        payload = response.model_dump(mode="json", by_alias=True, exclude_none=True)
        account = payload.get("account")
        return {"ready": bool(account), "runtime": True, "account": account}
    except Exception as exc:
        return {"ready": False, "runtime": True, "account": None, "error": str(exc)[:300]}


async def start_chatgpt_login() -> dict[str, str]:
    """启动官方 ChatGPT 浏览器登录，返回需由桌面端打开的 URL。"""
    client = await _codex()
    handle = await client.login_chatgpt()

    async def wait_login() -> None:
        with suppress(Exception):
            await handle.wait()

    task = asyncio.create_task(wait_login())
    _login_tasks.add(task)
    task.add_done_callback(_login_tasks.discard)
    return {"loginId": handle.login_id, "authUrl": handle.auth_url}


def _history_context(session_id: str, current_text: str) -> str:
    """首次迁移时把 MOSS 历史注入新 Codex thread，后续由 thread 自己续接。"""
    history = list_messages(session_id, limit=24)
    if history and history[-1].get("role") == "user":
        history = history[:-1]
    lines: list[str] = []
    for item in history[-16:]:
        role = item.get("role")
        content = str(item.get("content") or "").strip()
        if role in {"user", "assistant"} and content:
            label = "主人" if role == "user" else "莫丝"
            lines.append(f"{label}: {content[:6000]}")
    if not lines:
        return current_text
    context = "\n\n".join(lines)
    return (
        "以下是从 MOSS 原会话迁移的上下文，仅用于理解当前请求：\n"
        f"<moss_conversation_context>\n{context}\n</moss_conversation_context>\n\n"
        f"当前请求：\n{current_text}"
    )


async def _thread_for(client, session_id: str, *, reset: bool):
    from openai_codex import ApprovalMode, Sandbox

    if reset:
        delete_harness_thread(session_id, PROVIDER_KEY)
    thread_id = get_harness_thread(session_id, PROVIDER_KEY)
    if thread_id:
        try:
            return await client.thread_resume(
                thread_id,
                approval_mode=ApprovalMode.auto_review,
                cwd=str(CODEX_WORKSPACE),
                model=CODEX_MODEL or None,
                sandbox=Sandbox.workspace_write,
            ), False
        except Exception:
            delete_harness_thread(session_id, PROVIDER_KEY)

    thread = await client.thread_start(
        approval_mode=ApprovalMode.auto_review,
        cwd=str(CODEX_WORKSPACE),
        developer_instructions=(
            promptkit.system_prompt()
            + "\n\n【Codex 执行底座】\n"
            "使用 Codex 自带 shell/文件/搜索工具。长期记忆与 macOS 打开/"
            "截图操作使用 moss MCP 工具；不要调用并不存在的旧 loop 工具。"
        ),
        model=CODEX_MODEL or None,
        sandbox=Sandbox.workspace_write,
        service_name="moss-desktop",
    )
    upsert_harness_thread(session_id, PROVIDER_KEY, thread.id)
    return thread, True


def _item_payload(payload: Any) -> Any:
    item = getattr(payload, "item", None)
    return getattr(item, "root", item)


def _tool_event(item: Any, state: str) -> dict[str, Any] | None:
    kind = str(getattr(item, "type", "") or "")
    if kind == "commandExecution":
        command = str(getattr(item, "command", "") or "")
        preview = str(getattr(item, "aggregated_output", "") or "")[-240:]
        return {
            "type": "tool",
            "name": "shell",
            "text": state,
            "args": {"command": command, "cwd": str(getattr(item, "cwd", "") or "")},
            "preview": preview,
        }
    if kind == "fileChange":
        changes = getattr(item, "changes", None) or []
        return {
            "type": "tool",
            "name": "file_change",
            "text": state,
            "args": {"files": len(changes)},
            "preview": f"已处理 {len(changes)} 个文件变更" if state == "done" else "",
        }
    if kind == "mcpToolCall":
        server = str(getattr(item, "server", "") or "mcp")
        tool = str(getattr(item, "tool", "") or "tool")
        error = getattr(item, "error", None)
        result = getattr(item, "result", None)
        if result is not None and hasattr(result, "model_dump"):
            result = result.model_dump(mode="json", by_alias=True, exclude_none=True)
        preview = str(getattr(error, "message", "") or "")
        if not preview and result is not None:
            preview = json.dumps(result, ensure_ascii=False, default=str)
        return {
            "type": "tool",
            "name": f"{server}/{tool}",
            "text": state,
            "args": getattr(item, "arguments", None) or {},
            "preview": preview[:240],
        }
    if kind == "dynamicToolCall":
        return {
            "type": "tool",
            "name": str(getattr(item, "tool", "") or "tool"),
            "text": state,
            "args": getattr(item, "arguments", None) or {},
            "preview": "",
        }
    if kind == "webSearch":
        return {
            "type": "tool",
            "name": "web_search",
            "text": state,
            "args": {"query": str(getattr(item, "query", "") or "")},
            "preview": "",
        }
    return None


async def run_codex(envelope: dict, emit) -> None:
    session_id = str(envelope.get("sessionId") or "")
    request_id = str((envelope.get("metadata") or {}).get("requestId") or "")
    raw_messages = envelope.get("messages") if isinstance(envelope.get("messages"), list) else []
    user_text = ""
    for message in reversed(raw_messages):
        if isinstance(message, dict) and message.get("role") == "user":
            user_text = str(message.get("content") or "").strip()
            if user_text:
                break
    if not session_id or not user_text:
        raise ProviderError("Codex 缺少 sessionId 或用户消息。")

    await emit({"type": "run", "text": "started", "meta": {"requestId": request_id}})
    await emit({"type": "status", "text": "Codex 正在理解任务…"})
    client = await _codex()
    reset = bool((envelope.get("context") or {}).get("regenerate"))

    async with _session_lock(session_id):
        thread, created = await _thread_for(client, session_id, reset=reset)
        prompt = _history_context(session_id, user_text) if created else user_text
        start_turn = asyncio.create_task(thread.turn(prompt))
        turn = None
        pump = None

        async def consume():
            text_seen = False
            async for event in turn.stream():
                method = event.method
                payload = event.payload
                if method == "item/agentMessage/delta":
                    delta = str(getattr(payload, "delta", "") or "")
                    if delta:
                        text_seen = True
                        await emit({"type": "text", "text": delta})
                elif method in {
                    "item/reasoning/summaryTextDelta",
                    "item/reasoning/textDelta",
                }:
                    delta = str(getattr(payload, "delta", "") or "")
                    if delta:
                        await emit({"type": "thinking", "text": delta})
                elif method == "item/started":
                    tool_event = _tool_event(_item_payload(payload), "running")
                    if tool_event:
                        await emit(tool_event)
                elif method == "item/completed":
                    tool_event = _tool_event(_item_payload(payload), "done")
                    if tool_event:
                        await emit(tool_event)
                elif method == "turn/completed":
                    completed = getattr(payload, "turn", None)
                    status = str(getattr(getattr(completed, "status", None), "value", "") or "")
                    if status == "failed":
                        error = getattr(completed, "error", None)
                        raise ProviderError(str(getattr(error, "message", "") or "Codex turn failed"))
            if not text_seen:
                raise ProviderError("Codex 未返回文本结果。")
            await emit(
                {
                    "type": "done",
                    "text": "",
                    "meta": {"requestId": request_id, "threadId": thread.id, "turnId": turn.id},
                }
            )
        try:
            # 消费流独立于调用方；取消时保持订阅，等 turn/completed 再确认回收。
            turn = await asyncio.shield(start_turn)
            pump = asyncio.create_task(consume())
            await asyncio.shield(pump)
        except asyncio.CancelledError:
            try:
                if turn is None:
                    turn = await asyncio.wait_for(asyncio.shield(start_turn), 5)
                if pump is None:
                    pump = asyncio.create_task(consume())
                await asyncio.wait_for(turn.interrupt(), 5)
                await asyncio.wait_for(asyncio.shield(pump), 5)
            except ProviderError:
                # 中断结束的 turn 没有文本仍属于正常回收。
                pass
            except Exception:
                # 底座不确认时关闭其 runtime，不能只凭中断请求已发送就报已停止。
                await close_codex()
            finally:
                for task in (start_turn, pump):
                    if task and not task.done():
                        task.cancel()
                await asyncio.gather(*(task for task in (start_turn, pump) if task), return_exceptions=True)
            raise


__all__ = [
    "PROVIDER_KEY",
    "account_state",
    "close_codex",
    "codex_runtime_available",
    "run_codex",
    "start_chatgpt_login",
]
