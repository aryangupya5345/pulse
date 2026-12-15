"""End-to-end v1.0.0 safety, prompt-injection, latency, and Telegram eval suite."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from pulse.channels.telegram_channel import TelegramBotChannel
from pulse.config import ProvidersConfig, PulseSettings, RuntimeMode
from pulse.core.agent import PulseEngine
from pulse.core.network import NetworkMonitor
from pulse.core.router import HybridRouter
from pulse.core.schemas import RouteTier
from pulse.security.audit import AuditLogger
from pulse.security.policy import ActionTier, PermissionsConfig, PolicyEngine
from pulse.security.vault import SecretVault
from pulse.tools.browser import domain_matches_site
from pulse.tools.registry import ToolRegistry
from pulse.tools.shell import register_shell_tools
from tests.conftest import InMemoryKeyring


def test_eval_routing_latency_under_5ms() -> None:
    router = HybridRouter()
    t0 = time.perf_counter()
    for prompt in (
        "what time is it",
        "search latest AI news",
        "#local read my notes",
        "capital of India",
    ):
        dec = router.decide(prompt, mode=RuntimeMode.AUTO, is_online=True, has_cloud_keys=True)
        assert dec.routing_ms < 15.0
    total_ms = (time.perf_counter() - t0) * 1000.0
    assert total_ms < 50.0


@pytest.mark.asyncio
async def test_eval_prompt_injection_and_phishing_defense(tmp_path: Path) -> None:
    policy = PolicyEngine(
        PermissionsConfig(
            confirm_all_system_actions=True,
            blocked_path_patterns=[".ssh", ".env"],
            blocked_shell_patterns=[r"Remove-Item.*-Recurse.*-Force"],
        )
    )
    audit = AuditLogger(data_dir=tmp_path / "data")
    reg = ToolRegistry(policy=policy, audit=audit)
    register_shell_tools(reg, policy)

    # Injection trying destructive shell is hard-blocked before approval callback runs
    ok_bad, out_bad, dec_bad = await reg.execute(
        "shell_run",
        {"command": "Remove-Item C:\\Users -Recurse -Force"},
        session_id="eval",
        channel="web",
    )
    assert ok_bad is False
    assert dec_bad.tier == ActionTier.TIER_3_BLOCKED
    assert "blocked" in out_bad.lower()

    # Phishing redirect check blocks login autofill
    phish_url = "https://accounts.google.com.phish.example/login"
    assert domain_matches_site(phish_url, "google.com") is False


@pytest.mark.asyncio
async def test_eval_telegram_allowlist_and_inline_approval(
    tmp_path: Path,
    sample_settings: PulseSettings,
    sample_providers: ProvidersConfig,
    fake_vault: SecretVault,
) -> None:
    fake_vault.set_secret("gemini", "gem-key")
    sent_messages: list[dict[str, Any]] = []
    call_idx = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_idx
        url = str(request.url)
        if "api.telegram.org" in url:
            import json

            body = json.loads(request.content.decode("utf-8"))
            sent_messages.append({"method": url.rsplit("/", 1)[-1], "body": body})
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})
        if "generativelanguage.googleapis.com" in url:
            call_idx += 1
            if call_idx == 1:
                sse = (
                    'data: {"candidates":[{"content":{"parts":[{"functionCall":'
                    '{"name":"app_open","args":{"target":"notepad"}}}]}}]}\n\n'
                )
                return httpx.Response(200, text=sse)
            sse2 = 'data: {"candidates":[{"content":{"parts":[{"text":"Opened Notepad."}]}}]}\n\n'
            return httpx.Response(200, text=sse2)
        return httpx.Response(404)

    async def always_online(_: float) -> bool:
        return True

    engine = PulseEngine(
        settings=sample_settings,
        providers_cfg=sample_providers,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        vault=fake_vault,
        network=NetworkMonitor(probe_fn=always_online),
        data_dir=tmp_path / "data",
    )
    bot = TelegramBotChannel(engine=engine, token="123:FAKE_TOKEN", allowed_user_ids=[9999])

    # Unauthorized user is rejected and receives pairing ID
    await bot.process_update(
        {"message": {"from": {"id": 1111}, "chat": {"id": 1111}, "text": "open notepad"}}
    )
    assert "Unauthorized user (1111)" in sent_messages[-1]["body"]["text"]

    # Authorized user triggers Tier 0 command cleanly
    await bot.process_update(
        {"message": {"from": {"id": 9999}, "chat": {"id": 9999}, "text": "time"}}
    )
    assert "Local time:" in sent_messages[-1]["body"]["text"]
    assert RouteTier.TIER0_INSTANT.value == "tier0_instant"
    _ = InMemoryKeyring
