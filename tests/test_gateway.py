"""Integration tests for Pulse FastAPI gateway HTTP and WebSocket routes."""

from __future__ import annotations

import httpx
from fastapi.testclient import TestClient

from pulse.config import ProvidersConfig, PulseSettings
from pulse.core.agent import PulseEngine
from pulse.core.network import NetworkMonitor
from pulse.core.schemas import RouteTier
from pulse.gateway.server import create_app
from pulse.security.vault import SecretVault


def _build_test_client(
    sample_settings: PulseSettings,
    sample_providers: ProvidersConfig,
    fake_vault: SecretVault,
) -> TestClient:
    fake_vault.set_secret("gemini", "super-secret-gemini-key")

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "generativelanguage.googleapis.com" in url:
            sse = 'data: {"candidates":[{"content":{"parts":[{"text":"Fast cloud answer"}]}}]}\n\n'
            return httpx.Response(200, text=sse)
        if request.url.path == "/api/ps":
            return httpx.Response(200, json={"models": []})
        if request.url.path == "/api/chat":
            return httpx.Response(
                200, text='{"message":{"content":"Private local reply"},"done":true}\n'
            )
        return httpx.Response(404)

    mock_http = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    async def _always_online(_: float) -> bool:
        return True

    net = NetworkMonitor(probe_fn=_always_online)
    engine = PulseEngine(
        settings=sample_settings,
        providers_cfg=sample_providers,
        http_client=mock_http,
        vault=fake_vault,
        network=net,
    )
    app = create_app(
        settings=sample_settings,
        providers_cfg=sample_providers,
        engine_override=engine,
    )
    return TestClient(app)


def test_gateway_health_and_providers_never_leak_secrets(
    sample_settings: PulseSettings,
    sample_providers: ProvidersConfig,
    fake_vault: SecretVault,
) -> None:
    with _build_test_client(sample_settings, sample_providers, fake_vault) as client:
        h = client.get("/health")
        assert h.status_code == 200
        assert h.json()["status"] == "ok"

        p = client.get("/v1/providers")
        assert p.status_code == 200
        raw_text = p.text
        assert "super-secret-gemini-key" not in raw_text
        gemini_entry = next(item for item in p.json() if item["name"] == "gemini")
        assert gemini_entry["keys_configured"] == 1


def test_gateway_chat_tier0_cloud_and_local_switch(
    sample_settings: PulseSettings,
    sample_providers: ProvidersConfig,
    fake_vault: SecretVault,
) -> None:
    with _build_test_client(sample_settings, sample_providers, fake_vault) as client:
        r0 = client.post("/v1/chat", json={"text": "time"})
        assert r0.status_code == 200
        assert r0.json()["tier"] == RouteTier.TIER0_INSTANT.value

        r_cloud = client.post("/v1/chat", json={"text": "explain DNS caching"})
        assert r_cloud.status_code == 200
        assert r_cloud.json()["tier"] == RouteTier.CLOUD_FLASH.value
        assert r_cloud.json()["reply"] == "Fast cloud answer"

        r_local = client.post("/v1/chat", json={"text": "#local keep this offline"})
        assert r_local.status_code == 200
        assert r_local.json()["tier"] == RouteTier.LOCAL_OLLAMA.value
        assert r_local.json()["reply"] == "Private local reply"


def test_gateway_websocket_streams_tokens(
    sample_settings: PulseSettings,
    sample_providers: ProvidersConfig,
    fake_vault: SecretVault,
) -> None:
    with (
        _build_test_client(sample_settings, sample_providers, fake_vault) as client,
        client.websocket_connect("/v1/ws") as ws,
    ):
        ws.send_json({"text": "hello cloud", "session_id": "ws1"})
        frames = []
        while True:
            msg = ws.receive_json()
            frames.append(msg)
            if msg["type"] == "done":
                break
        assert frames[0]["type"] == "meta"
        assert any(f["type"] == "token" and f["delta"] == "Fast cloud answer" for f in frames)
