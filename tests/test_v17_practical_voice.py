"""Tests for v1.7.0: media-aware DSP/AGC, gossip filter, universal context search & typing."""

from __future__ import annotations

import numpy as np

from pulse.core.intent_gate import IntentVerdict, classify_utterance, strip_ignore_marker
from pulse.core.tier0 import Tier0Executor
from pulse.tools.context_actions import ActiveAppContext, classify_app_kind
from pulse.voice.audio_dsp import apply_far_field_agc, enhance_speech_pcm16


def test_far_field_agc_boosts_quiet_voice_without_amplifying_dead_silence() -> None:
    rng = np.random.default_rng(42)
    t = np.linspace(0, 0.8, 12800, endpoint=False, dtype=np.float32)
    quiet_speech = (0.0025 * np.sin(2.0 * np.pi * 440.0 * t)).astype(np.float32)
    boosted = apply_far_field_agc(quiet_speech, 16000)
    in_rms = float(np.sqrt(np.mean(quiet_speech**2)))
    out_rms = float(np.sqrt(np.mean(boosted**2)))
    assert out_rms > in_rms * 5.0
    assert float(np.max(np.abs(boosted))) <= 1.0

    # Dead silence / muted mic stays untouched.
    silence = (0.00002 * rng.standard_normal(6400)).astype(np.float32)
    out_sil = apply_far_field_agc(silence, 16000)
    assert np.allclose(silence, out_sil)


def test_bandpass_reduces_low_bass_rumble_during_media() -> None:
    t = np.linspace(0, 0.5, 8000, endpoint=False, dtype=np.float32)
    bass = (0.2 * np.sin(2.0 * np.pi * 50.0 * t)).astype(np.float32)
    voice = (0.01 * np.sin(2.0 * np.pi * 1000.0 * t)).astype(np.float32)
    pcm = np.clip(np.round((bass + voice) * 32767.0), -32768, 32767).astype(np.int16)
    enhanced = enhance_speech_pcm16(pcm, 16000, media_playing=True, enable_agc=False)

    # Check FFT power ratio: 50Hz bass must drop drastically relative to 1kHz voice.
    freqs = np.fft.rfftfreq(pcm.size, d=1.0 / 16000.0)
    raw_spec = np.abs(np.fft.rfft(pcm.astype(np.float32)))
    new_spec = np.abs(np.fft.rfft(enhanced.astype(np.float32)))
    idx_bass = int(np.argmin(np.abs(freqs - 50.0)))
    idx_voice = int(np.argmin(np.abs(freqs - 1000.0)))
    raw_ratio = raw_spec[idx_bass] / raw_spec[idx_voice]
    new_ratio = new_spec[idx_bass] / new_spec[idx_voice]
    assert new_ratio < raw_ratio * 0.2


def test_gossip_filter_separates_commands_from_side_talk() -> None:
    assert classify_utterance("Hey Pulse, how are you") == IntentVerdict.COMMAND
    assert classify_utterance("minimize") == IntentVerdict.COMMAND
    assert classify_utterance("search Aryan in chat") == IntentVerdict.COMMAND
    assert classify_utterance("open youtube in brave") == IntentVerdict.COMMAND
    assert classify_utterance("volume up") == IntentVerdict.COMMAND
    assert classify_utterance("type secret123") == IntentVerdict.COMMAND
    assert classify_utterance("kholo whatsapp") == IntentVerdict.COMMAND

    # Gossip / side conversation / third-party chat must be silently ignored.
    assert classify_utterance("bro did you eat dinner yet") == IntentVerdict.AMBIENT_IGNORE
    assert classify_utterance("bhai kal milte hain") == IntentVerdict.AMBIENT_IGNORE
    assert classify_utterance("he told me she was angry yesterday") == IntentVerdict.AMBIENT_IGNORE
    assert classify_utterance("yaar this movie is so boring") == IntentVerdict.AMBIENT_IGNORE
    assert classify_utterance("mummy kahan hai") == IntentVerdict.AMBIENT_IGNORE

    # Short follow-ups work right after Pulse spoke/acted.
    assert classify_utterance("second one", in_followup_window=True) == IntentVerdict.FOLLOWUP
    assert (
        classify_utterance("second one", in_followup_window=False)
        == IntentVerdict.AMBIENT_IGNORE
    )

    # STT [IGNORE] marker stripping.
    assert strip_ignore_marker("[IGNORE]") == (True, "")
    assert strip_ignore_marker(" [ignore] ") == (True, "")
    assert strip_ignore_marker("open notepad") == (False, "open notepad")


def test_classify_app_kind_universal_detection() -> None:
    assert classify_app_kind("Lo-fi Beats - YouTube - Brave", "brave.exe") == "youtube"
    assert classify_app_kind("WhatsApp", "WhatsApp.exe") == "whatsapp"
    assert classify_app_kind("Telegram", "Telegram.exe") == "telegram"
    assert classify_app_kind("pulse - Antigravity", "Antigravity.exe") == "vscode"
    assert classify_app_kind("Downloads", "explorer.exe") == "explorer"
    assert classify_app_kind("Spotify Free", "Spotify.exe") == "spotify"
    assert classify_app_kind("GitHub - Brave", "brave.exe") == "browser"
    assert classify_app_kind("Untitled - Notepad", "notepad.exe") == "other"

    locked = ActiveAppContext(1, "Enter App Lock Password", "WhatsApp.exe", "whatsapp")
    assert locked.is_sensitive_input()
    assert not ActiveAppContext(1, "YouTube - Brave", "brave.exe", "youtube").is_sensitive_input()


def test_tier0_universal_search_and_direct_typing() -> None:
    t0 = Tier0Executor()
    assert t0.match("search Sonia song") == "ctx_search:auto:Sonia song"
    assert t0.match("search for Aryan") == "ctx_search:auto:Aryan"
    assert t0.match("search Python docs in another tab") == "ctx_search:new_tab:Python docs"
    assert t0.match("search AI news in a new tab") == "ctx_search:new_tab:AI news"
    assert t0.match("search meeting in chat") == "ctx_search:in_chat:meeting"
    assert t0.match("search in this chat deadline") == "ctx_search:in_chat:deadline"

    # Case-preserving direct typing (e.g., passwords/messages).
    assert t0.match("type MyPass@123") == "ctx_type:0:MyPass@123"
    assert t0.match("Hey Pulse, type hello world and press enter") == "ctx_type:1:hello world"

    # Compound multi-step requests stay on LLM agent.
    assert t0.match("search lo-fi and play the first video") is None
    assert t0.match("type hello and click send") is None
    assert t0.match("search latest news on the web") is None
