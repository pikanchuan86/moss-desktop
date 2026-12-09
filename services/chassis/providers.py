"""模型流式客户端:openai / anthropic / openai-codex(Responses) + 多模态与智能路由。"""

import base64
import json
import re
import uuid
from dataclasses import dataclass, field

import httpx

from auth_store import load_advanced_xai_token, load_flagship_codex_token
from config_store import load_config
from settings import PROVIDERS


class ProviderError(RuntimeError):
    pass


@dataclass
class TurnResult:
    text: str = ""
    tool_calls: list = field(default_factory=list)
    stop_reason: str = ""


def all_providers() -> dict[str, dict]:
    merged = {k: dict(v) for k, v in PROVIDERS.items()}
    for pid, spec in (load_config().get("customProviders") or {}).items():
        if isinstance(spec, dict) and spec.get("base") and spec.get("model"):
            merged[pid] = dict(spec)
    return merged


def _parse_args(raw) -> dict:
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw or "{}")
        return parsed if isinstance(parsed, dict) else {"_raw": parsed}
    except Exception:
        return {"_raw": str(raw or "")[:2000]}


async def _iter_sse(resp, *, stop_done: bool = True):
    event_name = ""
    async for raw in resp.aiter_lines():
        line = raw.strip()
        if line.startswith("event:"):
            event_name = line[6:].strip()
        elif line.startswith("data:"):
            data = line[5:].strip()
            if stop_done and data == "[DONE]":
                break
            try:
                yield event_name, json.loads(data)
            except Exception:
                continue


def _split_attachments(m: dict) -> tuple[str, list[dict]]:
    text = m.get("content") or ""
    images = []
    file_notes = []
    for att in m.get("attachments") or []:
        if not isinstance(att, dict):
            continue
        if att.get("kind") == "image" and str(att.get("dataUrl") or "").startswith("data:image/"):
            images.append(att)
        elif att.get("kind") == "file":
            snippet = str(att.get("text") or "")[:12000]
            name = att.get("name") or "file"
            path = att.get("path") or ""
            header = f"[附件文件: {name}" + (f" ({path})" if path else "") + "]"
            file_notes.append(f"{header}\n{snippet}" if snippet else header)
    if file_notes:
        text = (text + "\n\n" + "\n\n".join(file_notes)).strip()
    return text, images


def _messages_openai(system, messages):
    out = [{"role": "system", "content": system}] if system else []
    for m in messages:
        if m["role"] == "tool":
            out.append({"role": "tool", "tool_call_id": m["tool_call_id"], "content": m["content"]})
        elif m["role"] == "assistant" and m.get("tool_calls"):
            out.append({
                "role": "assistant",
                "content": m.get("content") or None,
                "tool_calls": [
                    {"id": c["id"], "type": "function", "function": {"name": c["name"], "arguments": json.dumps(c["arguments"], ensure_ascii=False)}}
                    for c in m["tool_calls"]
                ],
            })
        else:
            text, images = _split_attachments(m)
            if m["role"] == "user" and images:
                parts = [{"type": "text", "text": text or "请查看附图。"}] + [
                    {"type": "image_url", "image_url": {"url": img["dataUrl"]}} for img in images
                ]
                out.append({"role": "user", "content": parts})
            else:
                out.append({"role": m["role"], "content": text})
    return out


def _messages_anthropic(messages):
    """Anthropic 要求 user/assistant 严格交替;连续 tool_result 必须并进同一条 user。"""
    out = []
    for m in messages:
        if m["role"] == "tool":
            block = {"type": "tool_result", "tool_use_id": m["tool_call_id"], "content": [{"type": "text", "text": m["content"][:30000]}]}
            if out and out[-1]["role"] == "user" and isinstance(out[-1].get("content"), list):
                out[-1]["content"].append(block)
            else:
                out.append({"role": "user", "content": [block]})
        elif m["role"] == "assistant" and m.get("tool_calls"):
            blocks = ([{"type": "text", "text": m["content"]}] if m.get("content") else []) + [
                {"type": "tool_use", "id": c["id"], "name": c["name"], "input": c["arguments"]}
                for c in m["tool_calls"]
            ]
            out.append({"role": "assistant", "content": blocks})
        else:
            role = m["role"]
            text, images = _split_attachments(m)
            if role == "user" and images:
                blocks = []
                for img in images:
                    if match := re.match(r"^data:(image/[a-zA-Z0-9.+-]+);base64,(.+)$", img["dataUrl"]):
                        blocks.append({"type": "image", "source": {"type": "base64", "media_type": match.group(1), "data": match.group(2)}})
                blocks.append({"type": "text", "text": text or "请查看附图。"})
                out.append({"role": "user", "content": blocks})
            elif out and out[-1]["role"] == role and isinstance(out[-1].get("content"), str):
                out[-1]["content"] = (out[-1]["content"] + "\n\n" + text).strip()
            else:
                out.append({"role": role, "content": text})
    return out


async def _stream_openai(client, cfg, system, messages, tools, on_thinking, on_text):
    payload = {
        "model": cfg["model"],
        "messages": _messages_openai(system, messages),
        "stream": True,
        "max_tokens": cfg.get("max_tokens", 4096),
        **(cfg.get("extra") if isinstance(cfg.get("extra"), dict) else {}),
    }
    if tools:
        payload["tools"] = [
            {"type": "function", "function": {"name": t["name"], "description": t["description"], "parameters": t["parameters"]}}
            for t in tools
        ]
        payload["tool_choice"] = "auto"
    headers = {"Authorization": f"Bearer {cfg['key']}", "Content-Type": "application/json"}
    result, calls = TurnResult(), {}
    async with client.stream("POST", cfg["base"].rstrip("/") + "/chat/completions", json=payload, headers=headers) as resp:
        if resp.status_code != 200:
            body = (await resp.aread()).decode("utf-8", "ignore")[:400]
            raise ProviderError(f"{cfg['model']} HTTP {resp.status_code}: {body}")
        async for _, chunk in _iter_sse(resp):
            choice = (chunk.get("choices") or [{}])[0]
            delta = choice.get("delta") or {}
            if thinking := (delta.get("reasoning_content") or delta.get("reasoning") or ""):
                await on_thinking(thinking)
            if content := (delta.get("content") or ""):
                result.text += content
                await on_text(content)
            for tc in delta.get("tool_calls") or []:
                slot = calls.setdefault(tc.get("index", 0), {"id": "", "name": "", "arguments": ""})
                if tc.get("id"):
                    slot["id"] = tc["id"]
                fn = tc.get("function") or {}
                slot["name"] += fn.get("name") or ""
                slot["arguments"] += fn.get("arguments") or ""
            if choice.get("finish_reason"):
                result.stop_reason = choice["finish_reason"]
    result.tool_calls = [
        {"id": calls[i]["id"] or f"call_{i}", "name": calls[i]["name"], "arguments": _parse_args(calls[i]["arguments"])}
        for i in sorted(calls) if calls[i]["name"]
    ]
    return result


async def _stream_anthropic(client, cfg, system, messages, tools, on_thinking, on_text):
    payload = {
        "model": cfg["model"], "system": system, "messages": _messages_anthropic(messages),
        "stream": True, "max_tokens": cfg.get("max_tokens", 8192),
    }
    if tools:
        payload["tools"] = [{"name": t["name"], "description": t["description"], "input_schema": t["parameters"]} for t in tools]
    headers = {
        "x-api-key": cfg["key"], "Authorization": f"Bearer {cfg['key']}",
        "anthropic-version": "2023-06-01", "Content-Type": "application/json", "User-Agent": "moss-desktop/0.2",
    }
    result, blocks = TurnResult(), {}
    async with client.stream("POST", cfg["base"].rstrip("/") + "/v1/messages", json=payload, headers=headers) as resp:
        if resp.status_code != 200:
            body = (await resp.aread()).decode("utf-8", "ignore")[:400]
            raise ProviderError(f"{cfg['model']} HTTP {resp.status_code}: {body}")
        async for event_name, data in _iter_sse(resp, stop_done=False):
            kind = data.get("type") or event_name
            if kind == "content_block_start":
                b = data.get("content_block") or {}
                blocks[data.get("index", 0)] = {"type": b.get("type"), "id": b.get("id", ""), "name": b.get("name", ""), "json": ""}
            elif kind == "content_block_delta":
                delta = data.get("delta") or {}
                dtype = delta.get("type")
                if dtype == "text_delta" and delta.get("text"):
                    result.text += delta["text"]
                    await on_text(delta["text"])
                elif dtype == "thinking_delta" and delta.get("thinking"):
                    await on_thinking(delta["thinking"])
                elif dtype == "input_json_delta":
                    slot = blocks.setdefault(data.get("index", 0), {"type": "tool_use", "json": ""})
                    slot["json"] = slot.get("json", "") + (delta.get("partial_json") or "")
            elif kind == "message_delta" and (stop := (data.get("delta") or {}).get("stop_reason")):
                result.stop_reason = stop
            elif kind == "error":
                raise ProviderError(f"{cfg['model']} stream error: {json.dumps(data)[:300]}")
    result.tool_calls = [
        {"id": blocks[i].get("id") or f"toolu_{i}", "name": blocks[i]["name"], "arguments": _parse_args(blocks[i].get("json"))}
        for i in sorted(blocks) if blocks[i].get("type") == "tool_use" and blocks[i].get("name")
    ]
    return result


def resolve_provider(cfg: dict) -> dict:
    """注入运行时凭证。旗舰=达利欧/Codex;高级=sexreba xAI;极速=Kimi env;自定义=config.json。"""
    out = dict(cfg)
    auth = str(out.get("auth") or "")
    loaders = {
        "flagship-codex": (load_flagship_codex_token, "旗舰 GPT-5.6 无可用 Codex 凭证。请在达利欧 Hermes 或本机 `codex` 重新登录。"),
        "advanced-xai": (load_advanced_xai_token, "高级 Grok 4.5 无可用凭证。请在 Hermes profile `sexreba` 重新登录 xAI。"),
    }
    if auth in loaders:
        loader, err_msg = loaders[auth]
        token, source = loader()
        if not token:
            raise ProviderError(err_msg)
        out["key"], out["auth_source"] = token, source
    return out


def provider_ready(cfg: dict) -> bool:
    if cfg.get("style") == "auto":
        return any(
            provider_ready(spec)
            for pid, spec in all_providers().items()
            if pid != "auto" and spec.get("style") != "codex-app-server"
        )
    try:
        return bool(resolve_provider(cfg).get("key"))
    except ProviderError:
        return False


def choose_smart_provider(user_text: str, *, working_dir: str = "", has_images: bool = False) -> tuple[str, str]:
    """智能路由：根据任务复杂度、是否配了自定义模型、凭证可用性挑选最优通道。"""
    providers = all_providers()
    ready_custom = [pid for pid, spec in providers.items() if spec.get("auth") == "custom-config" and provider_ready(spec)]
    short_query = len(user_text.strip()) <= 60 and not working_dir and not has_images and not re.search(r"分析|重构|架构|方案|排查|代码|写一个|优化|评估|对比", user_text)
    order = (
        ["fast", *ready_custom, "default", "advanced"]
        if short_query
        else [*ready_custom, "default", "advanced", "fast"]
    )
    for pid in order:
        spec = providers.get(pid)
        if spec and spec.get("style") not in {"auto", "codex-app-server"} and provider_ready(spec):
            reason = "快速问答路由" if pid == "fast" and short_query else ("自定义首选模型" if pid in ready_custom else "深度推理路由")
            return pid, reason
    return "default", "默认旗舰通道"


def _codex_headers(access_token: str) -> dict:
    headers = {
        "Authorization": f"Bearer {access_token}", "Content-Type": "application/json",
        "User-Agent": "codex_cli_rs/0.0.0 (Moss Desktop)", "originator": "codex_cli_rs",
        "OpenAI-Beta": "responses=experimental",
    }
    try:
        parts = access_token.split(".")
        if len(parts) >= 2:
            claims = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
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


def _messages_codex(messages):
    items = []
    for m in messages:
        role = m.get("role")
        if role == "user":
            text, images = _split_attachments(m)
            content = [{"type": "input_text", "text": text or "请查看附图。"}] + [
                {"type": "input_image", "image_url": img["dataUrl"]} for img in images
            ]
            items.append({"role": "user", "content": content})
        elif role == "assistant":
            if m.get("content") or not m.get("tool_calls"):
                items.append({"type": "message", "role": "assistant", "status": "completed", "content": [{"type": "output_text", "text": m.get("content") or ""}]})
            for call in m.get("tool_calls") or []:
                call_id = str(call.get("id") or uuid.uuid4())
                items.append({
                    "type": "function_call", "id": _fc_id(call_id), "call_id": call_id,
                    "name": call.get("name"), "arguments": json.dumps(call.get("arguments") or {}, ensure_ascii=False),
                })
        elif role == "tool":
            items.append({"type": "function_call_output", "call_id": m.get("tool_call_id"), "output": m.get("content") or ""})
    return items


async def _stream_codex(client, cfg, system, messages, tools, on_thinking, on_text):
    payload = {
        "model": cfg["model"], "instructions": system or "", "input": _messages_codex(messages),
        "store": False, "stream": True,
    }
    codex_tools = [
        {"type": "function", "name": t["name"], "description": t.get("description") or "", "strict": False,
         "parameters": t.get("parameters") or {"type": "object", "properties": {}}}
        for t in (tools or []) if t.get("name")
    ]
    if codex_tools:
        payload["tools"], payload["tool_choice"] = codex_tools, "auto"

    url = cfg["base"].rstrip("/") + "/responses"
    result, pending_calls = TurnResult(), {}
    async with client.stream("POST", url, json=payload, headers=_codex_headers(cfg["key"])) as resp:
        if resp.status_code != 200:
            body = (await resp.aread()).decode("utf-8", "ignore")[:500]
            if resp.status_code in (401, 403) and "daliou" in str(cfg.get("auth_source") or ""):
                from auth_store import load_codex_cli_token
                fallback, source = load_codex_cli_token()
                if fallback and fallback != cfg["key"]:
                    return await _stream_codex(client, {**cfg, "key": fallback, "auth_source": source}, system, messages, tools, on_thinking, on_text)
            raise ProviderError(f"{cfg['model']} HTTP {resp.status_code}: {body}")

        async for event_name, obj in _iter_sse(resp):
            kind = obj.get("type") or event_name
            if kind in ("response.output_text.delta", "response.text.delta") and obj.get("delta"):
                result.text += obj["delta"]
                await on_text(obj["delta"])
            elif kind in ("response.reasoning_text.delta", "response.reasoning_summary_text.delta") and obj.get("delta"):
                await on_thinking(obj["delta"])
            elif kind == "response.output_item.done":
                item = obj.get("item") or {}
                if item.get("type") == "function_call":
                    call_id = item.get("call_id") or item.get("id") or f"call_{uuid.uuid4().hex[:8]}"
                    pending_calls[call_id] = {"id": call_id, "name": item.get("name") or "", "arguments": _parse_args(item.get("arguments"))}
            elif kind == "response.completed":
                result.stop_reason = "completed"
            elif kind in ("error", "response.failed"):
                raise ProviderError(f"{cfg['model']} stream error: {json.dumps(obj)[:300]}")

    result.tool_calls = [c for c in pending_calls.values() if c.get("name")]
    return result


async def stream_turn(client: httpx.AsyncClient, cfg, system, messages, tools, on_thinking, on_text):
    cfg = resolve_provider(cfg)
    if not cfg.get("key"):
        raise ProviderError(f"{cfg.get('model')} 缺少凭证")
    runners = {"openai-codex": _stream_codex, "anthropic": _stream_anthropic}
    runner = runners.get(cfg.get("style") or "openai", _stream_openai)
    emitted, last_error = False, None

    async def _wrap(fn, chunk):
        nonlocal emitted
        emitted = True
        await fn(chunk)

    for _ in range(2):
        try:
            return await runner(client, cfg, system, messages, tools, lambda c: _wrap(on_thinking, c), lambda c: _wrap(on_text, c))
        except (httpx.TransportError, httpx.TimeoutException) as exc:
            last_error = exc
            if emitted:
                raise ProviderError(f"{cfg['model']} stream broke mid-way: {exc}")
    raise ProviderError(f"{cfg['model']} transport failed: {last_error}")
