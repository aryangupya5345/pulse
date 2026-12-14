"""Async streaming clients for Gemini, OpenAI-compatible APIs, and local Ollama."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx

from pulse.config import OllamaConfig, ProviderSpec
from pulse.core.schemas import ChatMessage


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


async def stream_gemini(
    client: httpx.AsyncClient,
    spec: ProviderSpec,
    api_key: str,
    messages: list[ChatMessage],
    system_prompt: str,
    timeout: httpx.Timeout,
) -> AsyncIterator[tuple[str, str]]:
    """Stream text chunks from Gemini REST API without exposing keys in URLs.

    Yields (model_used, text_delta). Falls back to spec.fallback_model on 429/404.
    """
    models_to_try = [spec.model]
    if spec.fallback_model and spec.fallback_model != spec.model:
        models_to_try.append(spec.fallback_model)

    contents: list[dict[str, Any]] = []
    for msg in messages:
        if msg.role == "system":
            continue
        role = "model" if msg.role == "assistant" else "user"
        contents.append({"role": role, "parts": [{"text": msg.content}]})

    payload: dict[str, Any] = {
        "contents": contents,
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "generationConfig": {"temperature": 0.4},
    }
    headers = {
        "x-goog-api-key": api_key,
        "Content-Type": "application/json",
    }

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
                        parts = candidate.get("content", {}).get("parts", [])
                        for part in parts:
                            text = part.get("text")
                            if isinstance(text, str) and text:
                                emitted_any = True
                                yield model_name, text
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
) -> AsyncIterator[tuple[str, str]]:
    """Stream text chunks from Groq, Cerebras, OpenRouter, or any OpenAI-compat API."""
    url = f"{spec.base_url.rstrip('/')}/chat/completions"
    formatted_msgs: list[dict[str, str]] = [{"role": "system", "content": system_prompt}]
    for msg in messages:
        if msg.role == "system":
            continue
        formatted_msgs.append({"role": msg.role, "content": msg.content})

    payload = {
        "model": spec.model,
        "messages": formatted_msgs,
        "stream": True,
        "temperature": 0.4,
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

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
                    yield spec.model, content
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
    model_override: str | None = None,
) -> AsyncIterator[tuple[str, str]]:
    """Stream text chunks from local Ollama on-demand with keep_alive TTL."""
    model_name = model_override or ollama_cfg.default_model
    url = f"{ollama_cfg.base_url.rstrip('/')}/api/chat"
    formatted_msgs: list[dict[str, str]] = [{"role": "system", "content": system_prompt}]
    for msg in messages:
        if msg.role == "system":
            continue
        formatted_msgs.append({"role": msg.role, "content": msg.content})

    payload = {
        "model": model_name,
        "messages": formatted_msgs,
        "stream": True,
        "keep_alive": ollama_cfg.keep_alive,
    }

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
                    yield model_name, content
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
