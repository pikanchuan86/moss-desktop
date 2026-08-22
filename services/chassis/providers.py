"""模型流式客户端:openai / anthropic / openai-codex(Responses)。

统一的中立消息格式(neutral):
  {"role":"user"|"assistant","content":str}
  {"role":"assistant","content":str,"tool_calls":[{"id","name","arguments":dict}]}
  {"role":"tool","tool_call_id":str,"name":str,"content":str}

stream_turn() 跑一轮:流式回调 thinking/text,返回本轮全文+工具调用请求。
失败显式抛 ProviderError(禁止静默降级)。
"""

import base64
import json
import re
import uuid
from dataclasses import dataclass, field

import httpx

from auth_store import load_advanced_xai_token, load_flagship_codex_token


class ProviderError(RuntimeError):
    pass


@dataclass
class TurnResult:
    text: str = ""
    tool_calls: list = field(default_factory=list)  # [{id,name,arguments:dict}]
    stop_reason: str = ""


# ---------------------------------------------------------------- 格式转换

def _tools_openai(tools):
    return [
        {
            "type": "function",
            "function": {
                "name": t["name"],
                "description": t["description"],
                "parameters": t["parameters"],
            },
        }
        for t in tools
    ]


def _tools_anthropic(tools):
    return [
        {"name": t["name"], "description": t["description"], "input_schema": t["parameters"]}
        for t in tools
    ]


def _messages_openai(system, messages):
    out = [{"role": "system", "content": system}] if system else []
    for m in messages:
        if m["role"] == "tool":
            out.append(
                {"role": "tool", "tool_call_id": m["tool_call_id"], "content": m["content"]}
            )
        elif m["role"] == "assistant" and m.get("tool_calls"):
            out.append(
                {
                    "role": "assistant",
                    "content": m.get("content") or None,
                    "tool_calls": [
                        {
                            "id": c["id"],
                            "type": "function",
                            "function": {
                                "name": c["name"],
                                "arguments": json.dumps(c["arguments"], ensure_ascii=False),
                            },
                        }
                        for c in m["tool_calls"]
                    ],
                }
            )
        else:
            out.append({"role": m["role"], "content": m.get("content") or ""})
    return out


def _messages_anthropic(messages):
    """Anthropic 要求 user/assistant 严格交替;连续 tool_result 必须并进同一条 user。"""
    out = []
    for m in messages:
        if m["role"] == "tool":
            block = {
                "type": "tool_result",
                "tool_use_id": m["tool_call_id"],
                "content": [{"type": "text", "text": m["content"][:30000]}],
            }
            if out and out[-1]["role"] == "user" and isinstance(out[-1].get("content"), list):
                out[-1]["content"].append(block)
            else:
                out.append({"role": "user", "content": [block]})
        elif m["role"] == "assistant" and m.get("tool_calls"):
            blocks = []
            if m.get("content"):
                blocks.append({"type": "text", "text": m["content"]})
            for c in m["tool_calls"]:
                blocks.append(
                    {"type": "tool_use", "id": c["id"], "name": c["name"], "input": c["arguments"]}
                )
            out.append({"role": "assistant", "content": blocks})
        else:
            role = m["role"]
            content = m.get("content") or ""
            if out and out[-1]["role"] == role and isinstance(out[-1].get("content"), str):
                out[-1]["content"] = (out[-1]["content"] + "\n\n" + content).strip()
            else:
                out.append({"role": role, "content": content})
    return out


# ---------------------------------------------------------------- openai 式

async def _stream_openai(client, cfg, system, messages, tools, on_thinking, on_text):
    payload = {
        "model": cfg["model"],
        "messages": _messages_openai(system, messages),
        "stream": True,
        "max_tokens": cfg.get("max_tokens", 4096),
    }
    extra = cfg.get("extra") if isinstance(cfg.get("extra"), dict) else {}
    payload.update(extra)
    if tools:
        payload["tools"] = _tools_openai(tools)
        payload["tool_choice"] = "auto"
    headers = {"Authorization": f"Bearer {cfg['key']}", "Content-Type": "application/json"}
    result = TurnResult()
    calls = {}  # index -> {id,name,arguments_str}
    async with client.stream(
        "POST", cfg["base"].rstrip("/") + "/chat/completions", json=payload, headers=headers
    ) as resp:
        if resp.status_code != 200:
            body = (await resp.aread()).decode("utf-8", "ignore")[:400]
            raise ProviderError(f"{cfg['model']} HTTP {resp.status_code}: {body}")
        async for raw in resp.aiter_lines():
            line = raw.strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                chunk = json.loads(data)
            except Exception:
                continue
            choice = (chunk.get("choices") or [{}])[0]
            delta = choice.get("delta") or {}
            thinking = delta.get("reasoning_content") or delta.get("reasoning") or ""
            if thinking:
                await on_thinking(thinking)
            content = delta.get("content") or ""
            if content:
                result.text += content
                await on_text(content)
            for tc in delta.get("tool_calls") or []:
                slot = calls.setdefault(
                    tc.get("index", 0), {"id": "", "name": "", "arguments": ""}
                )
                if tc.get("id"):
                    slot["id"] = tc["id"]
                fn = tc.get("function") or {}
                if fn.get("name"):
                    slot["name"] += fn["name"]
                if fn.get("arguments"):
                    slot["arguments"] += fn["arguments"]
            if choice.get("finish_reason"):
                result.stop_reason = choice["finish_reason"]
    for index in sorted(calls):
        slot = calls[index]
        if not slot["name"]:
            continue
        try:
            arguments = json.loads(slot["arguments"] or "{}")
        except Exception:
            arguments = {"_raw": slot["arguments"][:2000]}
        result.tool_calls.append(
            {"id": slot["id"] or f"call_{index}", "name": slot["name"], "arguments": arguments}
        )
    return result


# ------------------------------------------------------------- anthropic 式

async def _stream_anthropic(client, cfg, system, messages, tools, on_thinking, on_text):
    payload = {
        "model": cfg["model"],
        "system": system,
        "messages": _messages_anthropic(messages),
        "stream": True,
        "max_tokens": cfg.get("max_tokens", 8192),
    }
    if tools:
        payload["tools"] = _tools_anthropic(tools)
    headers = {
        "x-api-key": cfg["key"],
        "Authorization": f"Bearer {cfg['key']}",
        "anthropic-version": "2023-06-01",
        "Content-Type": "application/json",
        # kimi Coding Plan 会识别客户端;保持可识别但不冒充官方 CLI
        "User-Agent": "moss-desktop/0.1",
    }
    result = TurnResult()
    blocks = {}  # index -> {"type","id","name","json"}
    event_name = ""
    async with client.stream(
        "POST", cfg["base"].rstrip("/") + "/v1/messages", json=payload, headers=headers
    ) as resp:
        if resp.status_code != 200:
            body = (await resp.aread()).decode("utf-8", "ignore")[:400]
            raise ProviderError(f"{cfg['model']} HTTP {resp.status_code}: {body}")
        async for raw in resp.aiter_lines():
            line = raw.strip()
            if line.startswith("event:"):
                event_name = line[6:].strip()
                continue
            if not line.startswith("data:"):
                continue
            try:
                data = json.loads(line[5:].strip())
            except Exception:
                continue
            kind = data.get("type") or event_name
            if kind == "content_block_start":
                block = data.get("content_block") or {}
                blocks[data.get("index", 0)] = {
                    "type": block.get("type"),
                    "id": block.get("id", ""),
                    "name": block.get("name", ""),
                    "json": "",
                }
            elif kind == "content_block_delta":
                delta = data.get("delta") or {}
                dtype = delta.get("type")
                if dtype == "text_delta":
                    text = delta.get("text") or ""
                    if text:
                        result.text += text
                        await on_text(text)
                elif dtype == "thinking_delta":
                    thinking = delta.get("thinking") or ""
                    if thinking:
                        await on_thinking(thinking)
                elif dtype == "input_json_delta":
                    slot = blocks.setdefault(data.get("index", 0), {"type": "tool_use", "json": ""})
                    slot["json"] = slot.get("json", "") + (delta.get("partial_json") or "")
            elif kind == "message_delta":
                stop = (data.get("delta") or {}).get("stop_reason")
                if stop:
                    result.stop_reason = stop
            elif kind == "error":
                raise ProviderError(f"{cfg['model']} stream error: {json.dumps(data)[:300]}")
    for index in sorted(blocks):
        block = blocks[index]
        if block.get("type") != "tool_use" or not block.get("name"):
            continue
        try:
            arguments = json.loads(block.get("json") or "{}")
        except Exception:
            arguments = {"_raw": (block.get("json") or "")[:2000]}
        result.tool_calls.append(
            {"id": block.get("id") or f"toolu_{index}", "name": block["name"], "arguments": arguments}
        )
    return result


# ---------------------------------------------------------------- auth resolve


def resolve_provider(cfg: dict) -> dict:
    """注入运行时凭证。旗舰=达利欧/Codex;高级=sexreba xAI;极速=Kimi env。"""
    out = dict(cfg)
    auth = str(out.get("auth") or "")
    if auth == "flagship-codex":
        token, source = load_flagship_codex_token()
        if not token:
            raise ProviderError(
                "旗舰 GPT-5.6 无可用 Codex 凭证。请在达利欧 Hermes 或本机 `codex` 重新登录。"
            )
        out["key"] = token
        out["auth_source"] = source
    elif auth == "advanced-xai":
        token, source = load_advanced_xai_token()
        if not token:
            raise ProviderError(
                "高级 Grok 4.5 无可用凭证。请在 Hermes profile `sexreba` 重新登录 xAI。"
            )
        out["key"] = token
        out["auth_source"] = source
    return out


def provider_ready(cfg: dict) -> bool:
    try:
        resolved = resolve_provider(cfg)
        return bool(resolved.get("key"))
    except ProviderError:
        return False


# ---------------------------------------------------------------- openai-codex (Responses)


def _codex_headers(access_token: str) -> dict:
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json",
        "User-Agent": "codex_cli_rs/0.0.0 (Moss Desktop)",
        "originator": "codex_cli_rs",
        "OpenAI-Beta": "responses=experimental",
    }
    try:
        parts = access_token.split(".")
        if len(parts) >= 2:
            payload_b64 = parts[1] + "=" * (-len(parts[1]) % 4)
            claims = json.loads(base64.urlsafe_b64decode(payload_b64))
            acct = (claims.get("https://api.openai.com/auth") or {}).get("chatgpt_account_id")
            if isinstance(acct, str) and acct:
                headers["ChatGPT-Account-ID"] = acct
    except Exception:
        pass
    return headers


def _fc_id(call_id: str) -> str:
    value = (call_id or "").strip()
    if value.startswith("fc_"):
        return value
    if value.startswith("call_") and len(value) > 5:
        return "fc_" + value[5:]
    sanitized = re.sub(r"[^A-Za-z0-9_-]", "", value) or uuid.uuid4().hex[:24]
    return sanitized if sanitized.startswith("fc_") else f"fc_{sanitized[:48]}"


def _tools_codex(tools):
    out = []
    for t in tools or []:
        name = t.get("name")
        if not name:
            continue
        out.append(
            {
                "type": "function",
                "name": name,
                "description": t.get("description") or "",
                "strict": False,
                "parameters": t.get("parameters") or {"type": "object", "properties": {}},
            }
        )
    return out or None


def _messages_codex(messages):
    items = []
    for m in messages:
        role = m.get("role")
        if role == "user":
            items.append(
                {
                    "role": "user",
                    "content": [{"type": "input_text", "text": m.get("content") or ""}],
                }
            )
        elif role == "assistant" and m.get("tool_calls"):
            if m.get("content"):
                items.append(
                    {
                        "type": "message",
                        "role": "assistant",
                        "status": "completed",
                        "content": [{"type": "output_text", "text": m.get("content") or ""}],
                    }
                )
            for call in m["tool_calls"]:
                call_id = str(call.get("id") or uuid.uuid4())
                items.append(
                    {
                        "type": "function_call",
                        "id": _fc_id(call_id),
                        "call_id": call_id,
                        "name": call.get("name"),
                        "arguments": json.dumps(call.get("arguments") or {}, ensure_ascii=False),
                    }
                )
        elif role == "assistant":
            items.append(
                {
                    "type": "message",
                    "role": "assistant",
                    "status": "completed",
                    "content": [{"type": "output_text", "text": m.get("content") or ""}],
                }
            )
        elif role == "tool":
            items.append(
                {
                    "type": "function_call_output",
                    "call_id": m.get("tool_call_id"),
                    "output": m.get("content") or "",
                }
            )
    return items


async def _stream_codex(client, cfg, system, messages, tools, on_thinking, on_text):
    payload = {
        "model": cfg["model"],
        "instructions": system or "",
        "input": _messages_codex(messages),
        "store": False,
        "stream": True,
    }
    codex_tools = _tools_codex(tools)
    if codex_tools:
        payload["tools"] = codex_tools
        payload["tool_choice"] = "auto"

    url = cfg["base"].rstrip("/") + "/responses"
    headers = _codex_headers(cfg["key"])
    result = TurnResult()
    pending_calls = {}

    async with client.stream("POST", url, json=payload, headers=headers) as resp:
        if resp.status_code != 200:
            body = (await resp.aread()).decode("utf-8", "ignore")[:500]
            # 达利欧过期时,自动再试一次 Codex CLI 凭证
            if resp.status_code in (401, 403) and "daliou" in str(cfg.get("auth_source") or ""):
                from auth_store import load_codex_cli_token

                fallback, source = load_codex_cli_token()
                if fallback and fallback != cfg["key"]:
                    cfg = {**cfg, "key": fallback, "auth_source": source}
                    return await _stream_codex(
                        client, cfg, system, messages, tools, on_thinking, on_text
                    )
            raise ProviderError(f"{cfg['model']} HTTP {resp.status_code}: {body}")

        event_name = ""
        async for raw in resp.aiter_lines():
            line = raw.strip()
            if line.startswith("event:"):
                event_name = line[6:].strip()
                continue
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                obj = json.loads(data)
            except Exception:
                continue
            kind = obj.get("type") or event_name
            if kind in (
                "response.output_text.delta",
                "response.text.delta",
            ):
                delta = obj.get("delta") or ""
                if delta:
                    result.text += delta
                    await on_text(delta)
            elif kind in (
                "response.reasoning_text.delta",
                "response.reasoning_summary_text.delta",
            ):
                delta = obj.get("delta") or ""
                if delta:
                    await on_thinking(delta)
            elif kind == "response.output_item.done":
                item = obj.get("item") or {}
                if item.get("type") == "function_call":
                    call_id = item.get("call_id") or item.get("id") or f"call_{uuid.uuid4().hex[:8]}"
                    args_raw = item.get("arguments") or "{}"
                    try:
                        arguments = json.loads(args_raw) if isinstance(args_raw, str) else (args_raw or {})
                    except Exception:
                        arguments = {"_raw": str(args_raw)[:2000]}
                    pending_calls[call_id] = {
                        "id": call_id,
                        "name": item.get("name") or "",
                        "arguments": arguments if isinstance(arguments, dict) else {"_raw": arguments},
                    }
            elif kind == "response.completed":
                result.stop_reason = "completed"
            elif kind == "error" or kind == "response.failed":
                raise ProviderError(f"{cfg['model']} stream error: {json.dumps(obj)[:300]}")

    result.tool_calls = [pending_calls[k] for k in pending_calls if pending_calls[k].get("name")]
    return result


# ---------------------------------------------------------------- 对外入口

async def stream_turn(client: httpx.AsyncClient, cfg, system, messages, tools, on_thinking, on_text):
    cfg = resolve_provider(cfg)
    if not cfg.get("key"):
        raise ProviderError(f"{cfg.get('model')} 缺少凭证")
    style = cfg.get("style") or "openai"
    if style == "openai-codex":
        runner = _stream_codex
    elif style == "anthropic":
        runner = _stream_anthropic
    else:
        runner = _stream_openai
    emitted = False

    async def _on_thinking(chunk):
        nonlocal emitted
        emitted = True
        await on_thinking(chunk)

    async def _on_text(chunk):
        nonlocal emitted
        emitted = True
        await on_text(chunk)

    last_error = None
    for _attempt in range(2):
        try:
            return await runner(client, cfg, system, messages, tools, _on_thinking, _on_text)
        except (httpx.TransportError, httpx.TimeoutException) as exc:
            last_error = exc
            if emitted:
                raise ProviderError(f"{cfg['model']} stream broke mid-way: {exc}")
            continue
    raise ProviderError(f"{cfg['model']} transport failed: {last_error}")
