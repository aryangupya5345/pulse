"""Tests for voice STT/TTS, sentence streaming, speech cleanup, resampling, and active voice."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import numpy as np
import pytest

from pulse.channels.voice_channel import (
    VoiceChannel,
    parse_voice_confirmation,
    strip_wake_phrase,
)
from pulse.config import ProvidersConfig, PulseSettings, VoiceConfig
from pulse.core.agent import PulseEngine
from pulse.core.network import NetworkMonitor
from pulse.security.vault import SecretVault
from pulse.voice.audio import compute_rms, encode_wav_bytes, resample_pcm16
from pulse.voice.stt import IndianAccentSTT, build_indian_vocab_prompt
from pulse.voice.tts import clean_text_for_speech, pop_complete_sentences


def test_wav_encoding_rms_and_resampling() -> None:
    silence = np.zeros(1600, dtype=np.int16)
    assert compute_rms(silence) == 0.0

    tone = (np.sin(np.linspace(0, 20, 1600)) * 16000).astype(np.int16)
    assert compute_rms(tone) > 0.2

    wav = encode_wav_bytes(tone, sample_rate=16000)
    assert wav[:4] == b"RIFF"
    assert b"WAVE" in wav[:16]

    resampled = resample_pcm16(tone, 24000, 48000)
    assert len(resampled) == 3200
    assert resample_pcm16(tone, 24000, 24000) is tone


def test_speech_cleanup_and_sentence_splitter() -> None:
    raw = (
        "**Mumbai:** 29°C, clear tonight. "
        "See [Weather](https://weather.example.com/in/mumbai?q=1).\n"
        "Source: https://weather.example.com"
    )
    cleaned = clean_text_for_speech(raw)
    assert "**" not in cleaned
    assert "https://" not in cleaned
    assert "Source:" not in cleaned
    assert "Mumbai: 29°C, clear tonight." in cleaned

    sents, rem = pop_complete_sentences("First sentence. Second one! Partial")
    assert sents == ["First sentence.", "Second one!"]
    assert rem == "Partial"


def test_voice_confirmation_and_wake_phrase_parsing() -> None:
    assert parse_voice_confirmation("Yes, go ahead") is True
    assert parse_voice_confirmation("haan kar do") is True
    assert parse_voice_confirmation("haanji bilkul") is True
    assert parse_voice_confirmation("Okay") is True
    assert parse_voice_confirmation("No cancel it") is False
    assert parse_voice_confirmation("nahi mat karo") is False
    assert parse_voice_confirmation("rehne do") is False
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


@pytest.mark.asyncio
async def test_voice_channel_streams_sentences_into_tts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sample_settings: PulseSettings,
    sample_providers: ProvidersConfig,
    fake_vault: SecretVault,
) -> None:
    fake_vault.set_secret("gemini", "gem-key")

    def handler(request: httpx.Request) -> httpx.Response:
        if "generativelanguage.googleapis.com" in str(request.url):
            sse = (
                'data: {"candidates":[{"content":{"parts":[{"text":"First sentence. "}]}}]}\n\n'
                'data: {"candidates":[{"content":{"parts":[{"text":"Second sentence."}]}}]}\n\n'
            )
            return httpx.Response(200, text=sse)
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
    vc = VoiceChannel(engine)
    spoken_sentences: list[str] = []

    async def fake_speak_stream(sentence_iter: AsyncIterator[str]) -> bool:
        async for s in sentence_iter:
            spoken_sentences.append(s)
        return False

    monkeypatch.setattr(vc.tts, "speak_stream", fake_speak_stream)
    interrupted = await vc._stream_and_speak("tell me two facts", session_id="v1", mode=None)
    assert interrupted is False
    assert spoken_sentences == ["First sentence.", "Second sentence."]
