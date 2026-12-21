"""Tests for v1.3.0 on-demand vision engine, privacy capture blocklist, and media_control."""

from __future__ import annotations

import httpx
import pytest

from pulse.config import ProvidersConfig
from pulse.security.policy import ActionTier
from pulse.security.vault import SecretVault
from pulse.tools.media_control import classify_media_control
from pulse.tools.vision import (
    ask_gemini_vision,
    extract_json_object,
    is_capture_blocked,
    norm_to_pixel,
)


def test_norm_to_pixel_converts_and_clamps() -> None:
    assert norm_to_pixel(0, 0, 1920, 1080) == (0, 0)
    assert norm_to_pixel(1000, 1000, 1920, 1080) == (1919, 1079)
    assert norm_to_pixel(500, 500, 1920, 1080) == (960, 540)
    assert norm_to_pixel(-50, 1500, 1920, 1080) == (0, 1079)
    # Multi-monitor offset
    assert norm_to_pixel(500, 500, 1920, 1080, origin_x=1920, origin_y=0) == (2880, 540)


def test_privacy_capture_blocklist_protects_sensitive_windows() -> None:
    blocked = ["credential manager", "bitwarden", "windows security"]
    assert is_capture_blocked("Windows Security - Enter PIN", blocked) is not None
    assert is_capture_blocked("Bitwarden Vault", blocked) is not None
    assert is_capture_blocked("WhatsApp", blocked) is None
    assert is_capture_blocked("YouTube - Brave", blocked) is None


def test_extract_json_object_handles_markdown_fences() -> None:
    raw = '```json\n{"found": true, "x": 850, "y": 720, "label": "Skip Ad"}\n```'
    obj = extract_json_object(raw)
    assert obj is not None
    assert obj["found"] is True
    assert obj["x"] == 850


def test_media_control_policy_is_instant_for_playback() -> None:
    for act in (
        "play_pause",
        "forward_10",
        "backward_10",
        "fullscreen",
        "skip_ad",
        "skip_intro",
        "captions_toggle",
        "next_episode",
    ):
        dec = classify_media_control(act)
        assert dec.allowed is True
        assert dec.requires_approval is False

    bad = classify_media_control("delete_video")
    assert bad.allowed is False
    assert bad.tier == ActionTier.TIER_3_BLOCKED


@pytest.mark.asyncio
async def test_ask_gemini_vision_uses_header_key_and_parses_response(
    fake_vault: SecretVault,
) -> None:
    fake_vault.set_secret("gemini", "vis-secret")
    seen_headers: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.update(dict(request.headers))
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [{"text": '{"verified": true, "reason": "Sent"}'}]
                        }
                    }
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res = await ask_gemini_vision(
            client, fake_vault, ProvidersConfig(), b"\xff\xd8fakejpeg", "verify sent"
        )
    assert seen_headers.get("x-goog-api-key") == "vis-secret"
    assert extract_json_object(res) == {"verified": True, "reason": "Sent"}
