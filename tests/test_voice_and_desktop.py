"""Tests for v0.3.0 Indian-accent voice STT waterfall, VAD encoding, confirmations, and TTS."""

from __future__ import annotations

import httpx
import numpy as np
import pytest

from pulse.channels.voice_channel import parse_voice_confirmation, strip_wake_phrase
from pulse.config import ProvidersConfig, VoiceConfig
from pulse.security.vault import SecretVault
from pulse.voice.audio import compute_rms, encode_wav_bytes
from pulse.voice.stt import IndianAccentSTT, build_indian_vocab_prompt


def test_wav_encoding_and_rms_energy() -> None:
    silence = np.zeros(1600, dtype=np.int16)
    assert compute_rms(silence) == 0.0

    tone = (np.sin(np.linspace(0, 20, 1600)) * 16000).astype(np.int16)
    assert compute_rms(tone) > 0.2

    wav = encode_wav_bytes(tone, sample_rate=16000)
    assert wav[:4] == b"RIFF"
    assert b"WAVE" in wav[:16]


def test_voice_confirmation_and_wake_phrase_parsing() -> None:
    assert parse_voice_confirmation("Yes, go ahead") is True
    assert parse_voice_confirmation("haan kar do") is True
    assert parse_voice_confirmation("Okay") is True
    assert parse_voice_confirmation("No cancel it") is False
    assert parse_voice_confirmation("nahi mat karo") is False
    assert parse_voice_confirmation("check battery status") is None

    woke, rest = strip_wake_phrase("Hey Pulse, open chrome", ["hey pulse", "pulse"])
    assert woke is True
    assert rest == "open chrome"

    woke2, rest2 = strip_wake_phrase("what is the weather", ["hey pulse", "pulse"])
    assert woke2 is False
    assert rest2 == "what is the weather"


@pytest.mark.asyncio
async def test_indian_stt_waterfall_uses_deepgram_en_in_and_falls_back_to_gemini(
    fake_vault: SecretVault,
) -> None:
    wav = encode_wav_bytes(np.zeros(800, dtype=np.int16), sample_rate=16000)
    cfg = VoiceConfig(custom_vocab=["Pulse", "Aryan"])
    assert "Indian English" in build_indian_vocab_prompt(cfg.custom_vocab)

    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        if "api.deepgram.com" in str(request.url):
            assert "language=en-IN" in str(request.url)
            return httpx.Response(503, text="dg down")
        if "generativelanguage.googleapis.com" in str(request.url):
            return httpx.Response(
                200,
                json={"candidates": [{"content": {"parts": [{"text": "Open Chrome"}]}}]},
            )
        return httpx.Response(404)

    fake_vault.set_secret("deepgram", "dg-key")
    fake_vault.set_secret("gemini", "gem-key")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        stt = IndianAccentSTT(
            http_client=client,
            vault=fake_vault,
            voice_cfg=cfg,
            providers_cfg=ProvidersConfig(),
        )
        res = await stt.transcribe(wav)

    assert res.text == "Open Chrome"
    assert res.provider == "gemini-audio"
    assert len(seen_urls) == 2
