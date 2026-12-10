"""云端模型流式客户端：支持 OpenAI 兼容 / Anthropic 协议、多模态图片附件与智能路由。"""

import json
import re
from dataclasses import dataclass, field

import httpx

import settings
from config_store import load_config


class ProviderError(RuntimeError):
    pass


@dataclass
class TurnResult:
    text: str = ""
    tool_calls: list = field(default_factory=list)
    stop_reason: str = ""


def all_providers() -> dict[str, dict]:
    merged = {k: dict(v) for k, v in settings.PROVIDERS.items()}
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
    images, file_notes = [], []
    for att in m.get("attachments") or []:
        if not isinstance(att, dict):
            continue
        if att.get("kind") == "image" and str(att.get("dataUrl") or "").startswith("data:image/"):
            images.append(att)
        elif att.get("kind") == "file":
            snippet = str(att.get("text") or "")[:12000]
            header = f"[附件资料: {att.get('name') or 'file'}]"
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
                "role": "assistant", "content": m.get("content") or None,
                "tool_calls": [
                    {"id": c["id"], "type": "function", "function": {"name": c["name"], "arguments": json.dumps(c["arguments"], ensure_ascii=False)}}
                    for c in m["tool_calls"]
                ],
            })
        else:
            text, images = _split_attachments(m)
            if m["role"] == "user" and images:
                parts = [{"type": "text", "text": text or "请分析附图。"}] + [{"type": "image_url", "image_url": {"url": i["dataUrl"]}} for i in images]
                out.append({"role": "user", "content": parts})
            else:
                out.append({"role": m["role"], "content": text})
    return out


def _messages_anthropic(messages):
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
                blocks.append({"type": "text", "text": text or "请分析附图。"})
                out.append({"role": "user", "content": blocks})
            elif out and out[-1]["role"] == role and isinstance(out[-1].get("content"), str):
                out[-1]["content"] = (out[-1]["content"] + "\n\n" + text).strip()
            else:
                out.append({"role": role, "content": text})
    return out


async def _stream_openai(client, cfg, system, messages, tools, on_thinking, on_text):
    payload = {
        "model": cfg["model"], "messages": _messages_openai(system, messages),
        "stream": True, "max_tokens": cfg.get("max_tokens", 4096),
        **(cfg.get("extra") if isinstance(cfg.get("extra"), dict) else {}),
    }
    if tools:
        payload["tools"] = [{"type": "function", "function": {"name": t["name"], "description": t["description"], "parameters": t["parameters"]}} for t in tools]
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
        "anthropic-version": "2023-06-01", "Content-Type": "application/json", "User-Agent": "dingyuanying-cloud/1.0",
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


def provider_ready(cfg: dict) -> bool:
    if cfg.get("style") == "auto":
        return any(provider_ready(spec) for pid, spec in all_providers().items() if pid != "auto")
    return bool(str(cfg.get("key") or "").strip())


def choose_smart_provider(user_text: str, *, has_images: bool = False) -> tuple[str, str]:
    providers = all_providers()
    custom = [pid for pid, spec in providers.items() if spec.get("auth") == "custom-config" and provider_ready(spec)]
    short_query = len(user_text.strip()) <= 50 and not has_images and not re.search(r"策略|竞品|方案|复盘|拆解|报告|定位|策划|舆情", user_text)
    order = (["kimi", "deepseek", "qwen", *custom, "openai", "anthropic"] if short_query else [*custom, "anthropic", "openai", "qwen", "deepseek", "kimi"])
    for pid in order:
        spec = providers.get(pid)
        if spec and spec.get("style") != "auto" and provider_ready(spec):
            reason = "轻量快答路由" if short_query else ("自定义首选模型" if pid in custom else "深度策略路由")
            return pid, reason
    return "openai", "默认通道（待配置 API Key）"


async def stream_turn(client: httpx.AsyncClient, cfg, system, messages, tools, on_thinking, on_text):
    if not str(cfg.get("key") or "").strip():
        raise ProviderError(f"模型 {cfg.get('label') or cfg.get('model')} 未配置 API Key，请前往「设置中心」添加。")
    runner = _stream_anthropic if cfg.get("style") == "anthropic" else _stream_openai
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
