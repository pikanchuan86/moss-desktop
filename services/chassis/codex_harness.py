"""MOSS ↔ 官方 Codex App Server 适配器（支持按会话工作目录与外部 MCP 注入）。"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from contextlib import suppress
from pathlib import Path
from typing import Any

import promptkit
from extensions import list_mcp_servers, resolve_slash_skill
from providers import ProviderError
from settings import CODEX_MODEL, CODEX_WORKSPACE
from store import delete_harness_thread, get_harness_thread, list_messages, upsert_harness_thread

PROVIDER_KEY = "codex-harness"
_client = None
_client_lock = asyncio.Lock()
_session_locks: dict[str, asyncio.Lock] = {}
_login_tasks: set[asyncio.Task] = set()


def codex_runtime_available() -> bool:
    return bool(importlib.util.find_spec("openai_codex") and importlib.util.find_spec("codex_cli_bin"))


def _session_lock(session_id: str) -> asyncio.Lock:
    return _session_locks.setdefault(session_id, asyncio.Lock())


async def _codex():
    global _client
    if _client is not None:
        return _client
    async with _client_lock:
        if _client is not None:
            return _client
        if not codex_runtime_available():
            raise ProviderError("Codex SDK 未安装，请重启 MOSS 让底盘按 requirements.txt 安装依赖。")
        from openai_codex import AsyncCodex, CodexConfig

        mcp_entry = Path(__file__).with_name("moss_mcp.py")
        overrides = [
            f"mcp_servers.moss.command={json.dumps(sys.executable)}",
            f"mcp_servers.moss.args={json.dumps([str(mcp_entry)])}",
        ]
        for name, spec in list_mcp_servers().items():
            if isinstance(spec, dict) and spec.get("enabled", True) and spec.get("command"):
                overrides.append(f"mcp_servers.{name}.command={json.dumps(spec['command'])}")
                if spec.get("args"):
                    overrides.append(f"mcp_servers.{name}.args={json.dumps(spec['args'])}")
        config = CodexConfig(config_overrides=tuple(overrides), client_name="moss_desktop", client_title="MOSS Desktop")
        candidate = AsyncCodex(config=config)
        try:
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
        payload = (await (await _codex()).account()).model_dump(mode="json", by_alias=True, exclude_none=True)
        account = payload.get("account")
        return {"ready": bool(account), "runtime": True, "account": account}
    except Exception as exc:
        return {"ready": False, "runtime": True, "account": None, "error": str(exc)[:300]}


async def start_chatgpt_login() -> dict[str, str]:
    handle = await (await _codex()).login_chatgpt()

    async def wait_login() -> None:
        with suppress(Exception):
            await handle.wait()

    task = asyncio.create_task(wait_login())
    _login_tasks.add(task)
    task.add_done_callback(_login_tasks.discard)
    return {"loginId": handle.login_id, "authUrl": handle.auth_url}


def _history_context(session_id: str, current_text: str) -> str:
    history = list_messages(session_id, limit=24)
    if history and history[-1].get("role") == "user":
        history = history[:-1]
    lines = [
        f"{'主人' if m.get('role') == 'user' else '莫丝'}: {str(m.get('content') or '').strip()[:6000]}"
        for m in history[-16:]
        if m.get("role") in {"user", "assistant"} and str(m.get("content") or "").strip()
    ]
    if not lines:
        return current_text
    joined = "\n\n".join(lines)
    return (
        "以下是从 MOSS 原会话迁移的上下文，仅用于理解当前请求：\n"
        f"<moss_conversation_context>\n{joined}\n</moss_conversation_context>\n\n"
        f"当前请求：\n{current_text}"
    )


async def _thread_for(client, session_id: str, *, reset: bool, working_dir: str = "", query: str = "", active_skill: dict | None = None):
    from openai_codex import ApprovalMode, Sandbox

    if reset:
        delete_harness_thread(session_id, PROVIDER_KEY)
    cwd = working_dir if (working_dir and Path(working_dir).expanduser().is_dir()) else str(CODEX_WORKSPACE)
    common = dict(approval_mode=ApprovalMode.auto_review, cwd=cwd, model=CODEX_MODEL or None, sandbox=Sandbox.workspace_write)
    if thread_id := get_harness_thread(session_id, PROVIDER_KEY):
        try:
            return await client.thread_resume(thread_id, **common), False
        except Exception:
            delete_harness_thread(session_id, PROVIDER_KEY)

    thread = await client.thread_start(
        **common,
        developer_instructions=(
            promptkit.system_prompt(query=query, working_dir=cwd, active_skill=active_skill)
            + "\n\n【Codex 执行底座】\n使用 Codex 自带 shell/文件/搜索工具。长期记忆与 macOS 打开/"
            "截图操作使用 moss MCP 工具；不要调用并不存在的旧 loop 工具。"
        ),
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
        out = str(getattr(item, "aggregated_output", "") or "")
        name, args, preview, output = "shell", {"command": str(getattr(item, "command", "") or ""), "cwd": str(getattr(item, "cwd", "") or "")}, out[-240:], out[-6000:]
    elif kind == "fileChange":
        n = len(getattr(item, "changes", None) or [])
        name, args, preview, output = "file_change", {"files": n}, (f"已处理 {n} 个文件变更" if state == "done" else ""), ""
    elif kind == "mcpToolCall":
        result = getattr(item, "result", None)
        if result is not None and hasattr(result, "model_dump"):
            result = result.model_dump(mode="json", by_alias=True, exclude_none=True)
        out = str(getattr(getattr(item, "error", None), "message", "") or "")
        if not out and result is not None:
            out = json.dumps(result, ensure_ascii=False, default=str)
        name = f"{getattr(item, 'server', None) or 'mcp'}/{getattr(item, 'tool', None) or 'tool'}"
        args, preview, output = getattr(item, "arguments", None) or {}, out[:240], out[:6000]
    elif kind == "dynamicToolCall":
        name, args, preview, output = str(getattr(item, "tool", "") or "tool"), getattr(item, "arguments", None) or {}, "", ""
    elif kind == "webSearch":
        name, args, preview, output = "web_search", {"query": str(getattr(item, "query", "") or "")}, "", ""
    else:
        return None
    return {"type": "tool", "name": name, "text": state, "args": args, "preview": preview, "output": output}


async def run_codex(envelope: dict, emit) -> None:
    session_id = str(envelope.get("sessionId") or "")
    request_id = str((envelope.get("metadata") or {}).get("requestId") or "")
    working_dir = str(envelope.get("workingDir") or "")
    raw_messages = envelope.get("messages") if isinstance(envelope.get("messages"), list) else []
    user_text = next((str(m.get("content") or "").strip() for m in reversed(raw_messages) if isinstance(m, dict) and m.get("role") == "user" and str(m.get("content") or "").strip()), "")
    if not session_id or not user_text:
        raise ProviderError("Codex 缺少 sessionId 或用户消息。")

    active_skill, clean_text = resolve_slash_skill(user_text, working_dir)
    await emit({"type": "run", "text": "started", "meta": {"requestId": request_id}})
    await emit({"type": "status", "text": f"Codex 底座执行中（/{active_skill['name']}）…" if active_skill else "Codex 正在理解任务…"})
    client = await _codex()
    reset = bool((envelope.get("context") or {}).get("regenerate"))

    async with _session_lock(session_id):
        thread, created = await _thread_for(client, session_id, reset=reset, working_dir=working_dir, query=clean_text, active_skill=active_skill)
        prompt = _history_context(session_id, clean_text) if created else clean_text
        start_turn = asyncio.create_task(thread.turn(prompt))
        turn, pump = None, None

        async def consume():
            text_seen = False
            async for event in turn.stream():
                method, payload = event.method, event.payload
                if method == "item/agentMessage/delta":
                    if delta := str(getattr(payload, "delta", "") or ""):
                        text_seen = True
                        await emit({"type": "text", "text": delta})
                elif method in {"item/reasoning/summaryTextDelta", "item/reasoning/textDelta"}:
                    if delta := str(getattr(payload, "delta", "") or ""):
                        await emit({"type": "thinking", "text": delta})
                elif method in {"item/started", "item/completed"}:
                    if tool_event := _tool_event(_item_payload(payload), "running" if method == "item/started" else "done"):
                        await emit(tool_event)
                elif method == "turn/completed":
                    completed = getattr(payload, "turn", None)
                    if str(getattr(getattr(completed, "status", None), "value", "") or "") == "failed":
                        raise ProviderError(str(getattr(getattr(completed, "error", None), "message", "") or "Codex turn failed"))
            if not text_seen:
                raise ProviderError("Codex 未返回文本结果。")
            await emit({"type": "done", "text": "", "meta": {"requestId": request_id, "threadId": thread.id, "turnId": turn.id}})

        try:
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
                pass
            except Exception:
                await close_codex()
            finally:
                for task in (start_turn, pump):
                    if task and not task.done():
                        task.cancel()
                await asyncio.gather(*(t for t in (start_turn, pump) if t), return_exceptions=True)
            raise


__all__ = ["PROVIDER_KEY", "account_state", "close_codex", "codex_runtime_available", "run_codex", "start_chatgpt_login"]
