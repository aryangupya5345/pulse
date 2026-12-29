"""Tests for v1.6.0 instant Siri-like speed optimizations."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pytest

from pulse.channels.voice_channel import short_spoken_for_tier0
from pulse.config import VoiceConfig
from pulse.core.tier0 import Tier0Executor
from pulse.voice.tts import IndianAccentTTS


def test_tier0_matches_window_verbs_and_direct_browser_url(monkeypatch: pytest.MonkeyPatch) -> None:
    import pulse.tools.windows_os as win_os

    monkeypatch.setattr(
        win_os,
        "discover_app_executable",
        lambda name: Path("C:/fake/brave.exe") if "brave" in name else None,
    )
    monkeypatch.setattr(
        win_os,
        "can_resolve_local_app",
        lambda name: name in {"brave", "notepad", "whatsapp"},
    )

    t0 = Tier0Executor()
    assert t0.match("minimize") == "win:minimize"
    assert t0.match("minimize brave") == "win:minimize:brave"
    assert t0.match("minimize this window") == "win:minimize"
    assert t0.match("maximize this window") == "win:maximize"
    assert t0.match("switch to brave") == "win:focus:brave"
    assert t0.match("snap left") == "win:snap_left"
    assert t0.match("close this window") == "win:close"

    assert t0.match("open youtube in brave") == "open_url:brave:https://www.youtube.com"
    assert t0.match("open github.com in brave") == "open_url:brave:https://github.com"
    assert t0.match("open brave") == "open_app:brave"
    assert t0.match("open whatsapp") == "open_app:whatsapp"

    # Multi-step and unknown commands MUST stay on the full LLM planner.
    assert t0.match("open youtube in brave and search for sonia song") is None
    assert t0.match("open my secret folder and read notes") is None
    assert t0.match("close notepad") is None
    assert t0.match("open nonexistent_mystery_app_xyz") is None


def test_short_spoken_for_tier0_keeps_cached_ack() -> None:
    assert short_spoken_for_tier0("win:minimize:brave", "Minimized Brave.") == "Minimized."
    assert short_spoken_for_tier0("win:maximize", "Maximized Code.") == "Maximized."
    assert (
        short_spoken_for_tier0("open_url:brave:https://www.youtube.com", "Opened YouTube.")
        == "Opened."
    )
    assert short_spoken_for_tier0("open_app:notepad", "Launched notepad") == "Opened."
    assert (
        short_spoken_for_tier0("win:minimize:nope", "No open window matching 'nope'.")
        == "No open window matching 'nope'."
    )


@pytest.mark.asyncio
async def test_tts_pcm_cache_avoids_repeat_network_synthesis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pulse.voice.tts as tts_mod

    calls = 0
    fake_pcm = np.array([100, -100, 200, -200], dtype=np.int16)

    async def fake_synth(text: str, voice: str, rate: str) -> bytes:
        nonlocal calls
        calls += 1
        assert text == "Minimized."
        return b"FAKE_MP3"

    def fake_decode(_mp3: bytes, sample_rate: int = 24000) -> np.ndarray[Any, Any]:
        return fake_pcm

    monkeypatch.setattr(tts_mod, "synthesize_edge_tts_mp3", fake_synth)
    monkeypatch.setattr(tts_mod, "decode_mp3_to_pcm16", fake_decode)

    tts1 = IndianAccentTTS(VoiceConfig(), cache_dir=tmp_path)
    p1 = await tts1._synth_pcm("Minimized.")
    p2 = await tts1._synth_pcm("Minimized.")
    assert calls == 1
    assert p1 is not None and p2 is not None
    assert np.array_equal(p1, p2)

    # New instance hits on-disk PCM cache immediately without calling edge-tts.
    tts2 = IndianAccentTTS(VoiceConfig(), cache_dir=tmp_path)
    p3 = await tts2._synth_pcm("Minimized.")
    assert calls == 1
    assert p3 is not None
    assert np.array_equal(p3, fake_pcm)
