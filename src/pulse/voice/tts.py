"""Indian-accent neural TTS (edge-tts en-IN primary) with offline Windows SAPI fallback."""

from __future__ import annotations

import asyncio
import os
import subprocess
from typing import Any

import edge_tts
import miniaudio
import numpy as np

from pulse.config import VoiceConfig
from pulse.voice.audio import AudioPlayer


async def synthesize_edge_tts_mp3(text: str, voice: str, rate: str) -> bytes:
    """Synthesize spoken MP3 bytes using Microsoft Edge neural Indian English voices."""
    communicate = edge_tts.Communicate(text=text, voice=voice, rate=rate)
    chunks: list[bytes] = []
    async for msg in communicate.stream():
        if msg.get("type") == "audio":
            data = msg.get("data")
            if isinstance(data, bytes):
                chunks.append(data)
    return b"".join(chunks)


def decode_mp3_to_pcm16(mp3_bytes: bytes, sample_rate: int = 24000) -> np.ndarray[Any, Any]:
    """Decode in-memory MP3 bytes directly to int16 mono PCM with miniaudio."""
    decoded = miniaudio.decode(
        mp3_bytes,
        output_format=miniaudio.SampleFormat.SIGNED16,
        nchannels=1,
        sample_rate=sample_rate,
    )
    return np.frombuffer(decoded.samples, dtype=np.int16)


class IndianAccentTTS:
    """Fast interruptible Indian English TTS with automatic offline SAPI fallback."""

    def __init__(self, voice_cfg: VoiceConfig, player: AudioPlayer | None = None) -> None:
        self._cfg = voice_cfg
        self.player = player or AudioPlayer()
        self._sapi_proc: subprocess.Popen[str] | None = None

    def stop(self) -> None:
        """Immediately stop ongoing speech (barge-in)."""
        self.player.stop()
        if self._sapi_proc is not None and self._sapi_proc.poll() is None:
            self._sapi_proc.kill()
            self._sapi_proc = None

    async def speak(self, text: str) -> str:
        """Speak text aloud and return backend name used."""
        cleaned = " ".join(text.strip().split())
        if not cleaned:
            return "none"

        try:
            mp3_bytes = await synthesize_edge_tts_mp3(
                cleaned, voice=self._cfg.tts_voice, rate=self._cfg.tts_rate
            )
            if mp3_bytes:
                pcm = await asyncio.to_thread(decode_mp3_to_pcm16, mp3_bytes, 24000)
                await asyncio.to_thread(self.player.play_pcm_sync, pcm, 24000)
                return f"edge-tts:{self._cfg.tts_voice}"
        except Exception:
            pass

        await asyncio.to_thread(self._speak_sapi_sync, cleaned)
        return "windows-sapi"

    def _speak_sapi_sync(self, text: str) -> None:
        script = r"""
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
$inVoice = $s.GetInstalledVoices() |
    Where-Object { $_.VoiceInfo.Culture.Name -eq 'en-IN' } |
    Select-Object -First 1
if ($null -ne $inVoice) { $s.SelectVoice($inVoice.VoiceInfo.Name) }
$s.Rate = 1
$s.Speak($env:PULSE_TTS_TEXT)
$s.Dispose()
"""
        env = dict(os.environ)
        env["PULSE_TTS_TEXT"] = text
        self._sapi_proc = subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        self._sapi_proc.wait(timeout=30)
