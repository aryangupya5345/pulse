"""Async streaming clients with native tool-calling for Gemini, OpenAI-compat, and Ollama."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import httpx

from pulse.config import OllamaConfig, ProviderSpec
from pulse.core.schemas import ChatMessage, ToolCallRequest


class ProviderError(Exception):
    """Base error for provider request failures."""


class RateLimitError(ProviderError):
    """Raised on HTTP 429 quota/rate-limit responses."""

    def __init__(self, message: str, retry_after_s: float | None = None) -> None:
        super().__init__(message)
        self.retry_after_s = retry_after_s


class AuthenticationError(ProviderError):
    """Raised on HTTP 401/403 invalid or unauthorized keys."""


class ProviderUnavailableError(ProviderError):
    """Raised on network failures, timeouts, or 5xx upstream outages."""


@dataclass(slots=True)
class ModelChunk:
    """Single streamed piece from a provider: text token and/or tool call."""

    model: str
    text: str = ""
    tool_call: ToolCallRequest | None = None


def _parse_retry_after(headers: httpx.Headers) -> float | None:
    raw = headers.get("retry-after")
    if not raw:
        return None
    try:
        return max(1.0, float(raw.strip()))
    except ValueError:
        return None


def _raise_for_status(resp: httpx.Response, provider_name: str, detail: str = "") -> None:
    code = resp.status_code
    if 200 <= code < 300:
        return
    msg = f"{provider_name} returned HTTP {code}" + (f": {detail[:200]}" if detail else "")
    if code == 429:
        raise RateLimitError(msg, retry_after_s=_parse_retry_after(resp.headers))
    if code in (401, 403):
        raise AuthenticationError(msg)
    raise ProviderUnavailableError(msg)


def _to_gemini_contents(messages: list[ChatMessage]) -> list[dict[str, Any]]:
    contents: list[dict[str, Any]] = []
    for msg in messages:
        if msg.role == "system":
            continue
        if msg.role == "tool":
            contents.append(
                {
                    "role": "user",
                    "parts": [
                        {
                            "functionResponse": {
                                "name": msg.name or "tool",
                                "response": {"result": msg.content},
                            }
                        }
                    ],
                }
            )
            continue

        role = "model" if msg.role == "assistant" else "user"
        parts: list[dict[str, Any]] = []
        if msg.content:
            parts.append({"text": msg.content})
        for tc in msg.tool_calls:
            part: dict[str, Any] = {"functionCall": {"name": tc.name, "args": tc.arguments}}
            if tc.thought_signature:
                part["thoughtSignature"] = tc.thought_signature
            parts.append(part)
        if parts:
            contents.append({"role": role, "parts": parts})
    return contents


def _to_openai_messages(messages: list[ChatMessage], system_prompt: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
    for msg in messages:
        if msg.role == "system":
            continue
        if msg.role == "tool":
            out.append(
                {
                    "role": "tool",
                    "tool_call_id": msg.tool_call_id or "",
                    "content": msg.content,
                }
            )
            continue
        entry: dict[str, Any] = {"role": msg.role, "content": msg.content or None}
        if msg.tool_calls:
            entry["tool_calls"] = [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {"name": tc.name, "arguments": json.dumps(tc.arguments)},
                }
                for tc in msg.tool_calls
            ]
        elif msg.role == "user":
            entry["content"] = msg.content
        out.append(entry)
    return out


async def stream_gemini(
    client: httpx.AsyncClient,
    spec: ProviderSpec,
    api_key: str,
    messages: list[ChatMessage],
    system_prompt: str,
    timeout: httpx.Timeout,
    gemini_tools: list[dict[str, Any]] | None = None,
) -> AsyncIterator[ModelChunk]:
    """Stream text and functionCall parts from Gemini REST API."""
    models_to_try = [spec.model]
    if spec.fallback_model and spec.fallback_model != spec.model:
        models_to_try.append(spec.fallback_model)

    gen_cfg: dict[str, Any] = {"temperature": 0.3}
    if spec.thinking_budget is not None:
        gen_cfg["thinkingConfig"] = {"thinkingBudget": spec.thinking_budget}

    payload: dict[str, Any] = {
        "contents": _to_gemini_contents(messages),
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "generationConfig": gen_cfg,
    }
    if gemini_tools:
        payload["tools"] = gemini_tools

    headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
    last_error: ProviderError | None = None

    for idx, model_name in enumerate(models_to_try):
        url = f"{spec.base_url.rstrip('/')}/models/{model_name}:streamGenerateContent?alt=sse"
        emitted_any = False
        try:
            async with client.stream(
                "POST", url, headers=headers, json=payload, timeout=timeout
            ) as resp:
                if resp.status_code >= 400:
                    body = (await resp.aread()).decode("utf-8", errors="replace")
                    _raise_for_status(resp, f"{spec.name}:{model_name}", body)

                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if not data_str or data_str == "[DONE]":
                        continue
                    chunk = json.loads(data_str)
                    for candidate in chunk.get("candidates", []):
                        for part in candidate.get("content", {}).get("parts", []):
                            text = part.get("text")
                            if isinstance(text, str) and text:
                                emitted_any = True
                                yield ModelChunk(model=model_name, text=text)
                            fc = part.get("functionCall")
                            if isinstance(fc, dict) and fc.get("name"):
                                emitted_any = True
                                raw_args = fc.get("args")
                                args = raw_args if isinstance(raw_args, dict) else {}
                                sig = part.get("thoughtSignature")
                                yield ModelChunk(
                                    model=model_name,
                                    tool_call=ToolCallRequest(
                                        id=f"gem_{uuid.uuid4().hex[:10]}",
                                        name=str(fc["name"]),
                                        arguments=args,
                                        thought_signature=str(sig) if sig else None,
                                    ),
                                )
            return
        except (RateLimitError, ProviderUnavailableError) as exc:
            last_error = exc
            if emitted_any or idx == len(models_to_try) - 1:
                raise
        except httpx.TimeoutException as exc:
            raise ProviderUnavailableError(f"{spec.name} timed out: {exc}") from exc
        except httpx.RequestError as exc:
            raise ProviderUnavailableError(f"{spec.name} network error: {exc}") from exc

    if last_error is not None:
        raise last_error


async def stream_openai_compat(
    client: httpx.AsyncClient,
    spec: ProviderSpec,
    api_key: str,
    messages: list[ChatMessage],
    system_prompt: str,
    timeout: httpx.Timeout,
    openai_tools: list[dict[str, Any]] | None = None,
) -> AsyncIterator[ModelChunk]:
    """Stream text and tool_calls from Groq, Cerebras, OpenRouter, or OpenAI-compat APIs."""
    url = f"{spec.base_url.rstrip('/')}/chat/completions"
    payload: dict[str, Any] = {
        "model": spec.model,
        "messages": _to_openai_messages(messages, system_prompt),
        "stream": True,
        "temperature": 0.3,
    }
    if openai_tools:
        payload["tools"] = openai_tools

    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    tool_acc: dict[int, dict[str, str]] = {}

    try:
        async with client.stream(
            "POST", url, headers=headers, json=payload, timeout=timeout
        ) as resp:
            if resp.status_code >= 400:
                body = (await resp.aread()).decode("utf-8", errors="replace")
                _raise_for_status(resp, spec.name, body)

            async for line in resp.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if not data_str or data_str == "[DONE]":
                    break
                chunk = json.loads(data_str)
                choices = chunk.get("choices", [])
                if not choices:
                    continue
                delta = choices[0].get("delta", {})
                content = delta.get("content")
                if isinstance(content, str) and content:
                    yield ModelChunk(model=spec.model, text=content)

                for tc_delta in delta.get("tool_calls", []) or []:
                    idx = int(tc_delta.get("index", 0))
                    buf = tool_acc.setdefault(
                        idx, {"id": f"oai_{uuid.uuid4().hex[:10]}", "name": "", "args": ""}
                    )
                    if tc_delta.get("id"):
                        buf["id"] = str(tc_delta["id"])
                    fn = tc_delta.get("function", {})
                    if fn.get("name"):
                        buf["name"] += str(fn["name"])
                    if fn.get("arguments"):
                        buf["args"] += str(fn["arguments"])

        for idx in sorted(tool_acc):
            buf = tool_acc[idx]
            if not buf["name"]:
                continue
            try:
                parsed = json.loads(buf["args"]) if buf["args"].strip() else {}
                args = parsed if isinstance(parsed, dict) else {}
            except json.JSONDecodeError:
                args = {}
            yield ModelChunk(
                model=spec.model,
                tool_call=ToolCallRequest(id=buf["id"], name=buf["name"], arguments=args),
            )
    except httpx.TimeoutException as exc:
        raise ProviderUnavailableError(f"{spec.name} timed out: {exc}") from exc
    except httpx.RequestError as exc:
        raise ProviderUnavailableError(f"{spec.name} network error: {exc}") from exc


async def stream_ollama(
    client: httpx.AsyncClient,
    ollama_cfg: OllamaConfig,
    messages: list[ChatMessage],
    system_prompt: str,
    timeout: httpx.Timeout,
    openai_tools: list[dict[str, Any]] | None = None,
    model_override: str | None = None,
) -> AsyncIterator[ModelChunk]:
    """Stream text and tool_calls from local Ollama on-demand with keep_alive TTL."""
    model_name = model_override or ollama_cfg.default_model
    url = f"{ollama_cfg.base_url.rstrip('/')}/api/chat"
    payload: dict[str, Any] = {
        "model": model_name,
        "messages": _to_openai_messages(messages, system_prompt),
        "stream": True,
        "keep_alive": ollama_cfg.keep_alive,
    }
    if openai_tools:
        payload["tools"] = openai_tools

    try:
        async with client.stream("POST", url, json=payload, timeout=timeout) as resp:
            if resp.status_code >= 400:
                body = (await resp.aread()).decode("utf-8", errors="replace")
                raise ProviderUnavailableError(
                    f"Ollama returned HTTP {resp.status_code}: {body[:200]}"
                )

            async for line in resp.aiter_lines():
                if not line.strip():
                    continue
                chunk = json.loads(line)
                if chunk.get("error"):
                    raise ProviderUnavailableError(f"Ollama error: {chunk['error']}")
                msg = chunk.get("message", {})
                content = msg.get("content")
                if isinstance(content, str) and content:
                    yield ModelChunk(model=model_name, text=content)
                for tc in msg.get("tool_calls", []) or []:
                    fn = tc.get("function", {})
                    if fn.get("name"):
                        raw_args = fn.get("arguments")
                        args = raw_args if isinstance(raw_args, dict) else {}
                        yield ModelChunk(
                            model=model_name,
                            tool_call=ToolCallRequest(
                                id=f"oll_{uuid.uuid4().hex[:10]}",
                                name=str(fn["name"]),
                                arguments=args,
                            ),
                        )
                if chunk.get("done") is True:
                    break
    except httpx.TimeoutException as exc:
        raise ProviderUnavailableError(f"Ollama timed out: {exc}") from exc
    except httpx.RequestError as exc:
        raise ProviderUnavailableError(
            f"Ollama unreachable at {ollama_cfg.base_url} (is Ollama running?): {exc}"
        ) from exc


async def list_ollama_running(client: httpx.AsyncClient, base_url: str) -> list[str]:
    """Return names of models currently loaded in Ollama memory."""
    url = f"{base_url.rstrip('/')}/api/ps"
    try:
        resp = await client.get(url, timeout=httpx.Timeout(2.0))
        if resp.status_code != 200:
            return []
        data = resp.json()
        return [
            str(m["name"])
            for m in data.get("models", [])
            if isinstance(m, dict) and "name" in m
        ]
    except Exception:
        return []


async def unload_ollama_models(client: httpx.AsyncClient, base_url: str) -> list[str]:
    """Unload all currently loaded Ollama models immediately to free RAM."""
    loaded = await list_ollama_running(client, base_url)
    unloaded: list[str] = []
    for model_name in loaded:
        try:
            resp = await client.post(
                f"{base_url.rstrip('/')}/api/generate",
                json={"model": model_name, "keep_alive": 0},
                timeout=httpx.Timeout(5.0),
            )
            if resp.status_code < 400:
                unloaded.append(model_name)
        except Exception:
            continue
    return unloaded
