"""Tests for multi-API waterfall failover, cooldowns, and Ollama fallback."""

from __future__ import annotations

import json

import httpx
import pytest

from pulse.config import ProvidersConfig, PulseSettings
from pulse.core.network import NetworkMonitor
from pulse.core.schemas import ChatMessage, RouteTier
from pulse.models.cooldown import CooldownRegistry
from pulse.models.providers import unload_ollama_models
from pulse.models.waterfall import WaterfallExecutor
from pulse.security.vault import SecretVault


@pytest.mark.asyncio
async def test_gemini_uses_header_not_query_param_and_streams(
    sample_settings: PulseSettings,
    sample_providers: ProvidersConfig,
    fake_vault: SecretVault,
) -> None:
    fake_vault.set_secret("gemini", "gemini-secret-1")
    seen_headers: dict[str, str] = {}
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        seen_headers.update(dict(request.headers))
        sse = (
            'data: {"candidates":[{"content":{"parts":[{"text":"Hello "}]}}]}\n\n'
            'data: {"candidates":[{"content":{"parts":[{"text":"world!"}]}}]}\n\n'
        )
        return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        wf = WaterfallExecutor(
            http_client=client,
            settings=sample_settings,
            providers_cfg=sample_providers,
            vault=fake_vault,
            cooldowns=CooldownRegistry(),
            network=NetworkMonitor(),
        )
        events = [
            ev
            async for ev, _tc in wf.stream_cloud_then_fallback(
                [ChatMessage(role="user", content="hi")], "sys"
            )
            if ev is not None
        ]

    assert seen_headers.get("x-goog-api-key") == "gemini-secret-1"
    assert "gemini-secret-1" not in seen_urls[0]
    tokens = "".join(e.delta for e in events if e.type == "token")
    assert tokens == "Hello world!"
    assert events[0].provider == "gemini"
    assert events[-1].type == "done"


@pytest.mark.asyncio
async def test_waterfall_rotates_to_groq_on_gemini_429_and_sets_cooldown(
    sample_settings: PulseSettings,
    sample_providers: ProvidersConfig,
    fake_vault: SecretVault,
) -> None:
    fake_vault.set_secret("gemini", "gem-1")
    fake_vault.set_secret("groq", "groq-1")
    cooldowns = CooldownRegistry()

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "generativelanguage.googleapis.com" in url:
            return httpx.Response(429, text='{"error":"rate limit"}')
        if "api.groq.com" in url:
            sse = (
                'data: {"choices":[{"delta":{"content":"From Groq!"}}]}\n\n'
                "data: [DONE]\n\n"
            )
            return httpx.Response(200, text=sse)
        return httpx.Response(500, text="unexpected")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        wf = WaterfallExecutor(
            http_client=client,
            settings=sample_settings,
            providers_cfg=sample_providers,
            vault=fake_vault,
            cooldowns=cooldowns,
            network=NetworkMonitor(),
        )
        events = [
            ev
            async for ev, _tc in wf.stream_cloud_then_fallback(
                [ChatMessage(role="user", content="hi")], "sys"
            )
            if ev is not None
        ]

    assert cooldowns.is_cooling_down("gemini", "vault:gem-1") is False  # key_label is vault:gemini
    assert cooldowns.is_cooling_down("gemini", "vault:gemini") is True
    assert "".join(e.delta for e in events if e.type == "token") == "From Groq!"
    assert events[0].provider == "groq"
    assert events[0].tier == RouteTier.CLOUD_FLASH


@pytest.mark.asyncio
async def test_waterfall_falls_back_to_ollama_when_all_cloud_fail(
    sample_settings: PulseSettings,
    sample_providers: ProvidersConfig,
    fake_vault: SecretVault,
) -> None:
    fake_vault.set_secret("gemini", "gem-1")

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "generativelanguage.googleapis.com" in url:
            return httpx.Response(503, text="upstream down")
        if "127.0.0.1:11434/api/chat" in url:
            body = json.loads(request.content.decode("utf-8"))
            assert body["keep_alive"] == "3m"
            ndjson = (
                '{"message":{"content":"Local "},"done":false}\n'
                '{"message":{"content":"Ollama"},"done":true}\n'
            )
            return httpx.Response(200, text=ndjson)
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        wf = WaterfallExecutor(
            http_client=client,
            settings=sample_settings,
            providers_cfg=sample_providers,
            vault=fake_vault,
            cooldowns=CooldownRegistry(),
            network=NetworkMonitor(),
        )
        events = [
            ev
            async for ev, _tc in wf.stream_cloud_then_fallback(
                [ChatMessage(role="user", content="hi")], "sys"
            )
            if ev is not None
        ]

    assert "".join(e.delta for e in events if e.type == "token") == "Local Ollama"
    assert events[0].tier == RouteTier.LOCAL_OLLAMA
    assert events[0].provider == "ollama"


@pytest.mark.asyncio
async def test_unload_ollama_models_sends_zero_keep_alive() -> None:
    unloaded_payloads: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/ps":
            return httpx.Response(200, json={"models": [{"name": "qwen3:4b"}]})
        if request.url.path == "/api/generate":
            unloaded_payloads.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json={"done": True})
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res = await unload_ollama_models(client, "http://127.0.0.1:11434")

    assert res == ["qwen3:4b"]
    assert unloaded_payloads == [{"model": "qwen3:4b", "keep_alive": 0}]
