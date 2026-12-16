"""Indian-accent neural TTS with natural speech cleanup and sentence-streaming pipeline."""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
from collections.abc import AsyncIterator
from typing import Any

import edge_tts
import miniaudio
import numpy as np

from pulse.config import VoiceConfig
from pulse.voice.audio import AudioPlayer

_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)]+)\)")
_URL_RE = re.compile(r"https?://(?:www\.)?([A-Za-z0-9.-]+)(?:/[^\s)]*)?")
_MD_DECOR_RE = re.compile(r"[`*_~#>]+")
_SOURCE_LINE_RE = re.compile(r"(?im)^source:\s*.*$")
_SENTENCE_END_RE = re.compile(r"(.+?(?:[.!?]+(?=\s|$)|\n+))", re.DOTALL)


def clean_text_for_speech(text: str) -> str:
    """Convert markdown/URLs into natural spoken Indian English phrasing."""
    cleaned = _SOURCE_LINE_RE.sub("", text)
    cleaned = _MD_LINK_RE.sub(r"\1", cleaned)
    cleaned = _URL_RE.sub(lambda m: m.group(1), cleaned)
    cleaned = _MD_DECOR_RE.sub("", cleaned)
    cleaned = cleaned.replace("—", ", ").replace("•", ", ")
    return " ".join(cleaned.split()).strip()


def pop_complete_sentences(buffer: str) -> tuple[list[str], str]:
    """Extract completed sentences from streaming LLM buffer, returning (sentences, remainder)."""
    sentences: list[str] = []
    pos = 0
    for match in _SENTENCE_END_RE.finditer(buffer):
        part = match.group(1).strip()
        if part:
            sentences.append(part)
        pos = match.end()
    return sentences, buffer[pos:].lstrip()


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
    """Fast interruptible Indian English TTS with sentence prefetch & barge-in."""

    def __init__(self, voice_cfg: VoiceConfig, player: AudioPlayer | None = None) -> None:
        self._cfg = voice_cfg
        self.player = player or AudioPlayer()
        self._sapi_proc: subprocess.Popen[str] | None = None
        self.interrupted = False

    def stop(self) -> None:
        """Immediately stop ongoing speech (barge-in)."""
        self.interrupted = True
        self.player.stop()
        if self._sapi_proc is not None and self._sapi_proc.poll() is None:
            self._sapi_proc.kill()
            self._sapi_proc = None

    async def _synth_pcm(self, text: str) -> np.ndarray[Any, Any] | None:
        spoken = clean_text_for_speech(text)
        if not spoken:
            return None
        try:
            mp3_bytes = await synthesize_edge_tts_mp3(
                spoken, voice=self._cfg.tts_voice, rate=self._cfg.tts_rate
            )
            if mp3_bytes:
                return await asyncio.to_thread(decode_mp3_to_pcm16, mp3_bytes, 24000)
        except Exception:
            return None
        return None

    async def speak(self, text: str, *, allow_barge_in: bool | None = None) -> str:
        """Speak text aloud cleanly; returns backend used."""
        self.interrupted = False
        spoken = clean_text_for_speech(text)
        if not spoken:
            return "none"

        use_barge = self._cfg.barge_in if allow_barge_in is None else allow_barge_in
        pcm = await self._synth_pcm(spoken)
        if pcm is not None:
            interrupted = await asyncio.to_thread(
                self.player.play_pcm_sync,
                pcm,
                24000,
                enable_barge_in=use_barge,
                barge_in_threshold=self._cfg.barge_in_rms_threshold,
            )
            self.interrupted = interrupted or self.player.barge_in_triggered
            return f"edge-tts:{self._cfg.tts_voice}"

        await asyncio.to_thread(self._speak_sapi_sync, spoken)
        return "windows-sapi"

    async def speak_stream(self, sentence_stream: AsyncIterator[str]) -> bool:
        """Play sentences as soon as each completes while prefetching the next sentence.

        Returns True if interrupted by user barge-in.
        """
        self.interrupted = False
        audio_queue: asyncio.Queue[tuple[str, asyncio.Task[np.ndarray[Any, Any] | None]] | None] = (
            asyncio.Queue(maxsize=4)
        )

        async def producer() -> None:
            try:
                async for sentence in sentence_stream:
                    if self.interrupted:
                        break
                    cleaned = clean_text_for_speech(sentence)
                    if not cleaned:
                        continue
                    task = asyncio.create_task(self._synth_pcm(cleaned))
                    await audio_queue.put((cleaned, task))
            finally:
                await audio_queue.put(None)

        prod_task = asyncio.create_task(producer())
        try:
            while True:
                item = await audio_queue.get()
                if item is None:
                    break
                text_chunk, synth_task = item
                if self.interrupted:
                    synth_task.cancel()
                    continue
                pcm = await synth_task
                if self.interrupted:
                    continue
                if pcm is not None:
                    interrupted = await asyncio.to_thread(
                        self.player.play_pcm_sync,
                        pcm,
                        24000,
                        enable_barge_in=self._cfg.barge_in,
                        barge_in_threshold=self._cfg.barge_in_rms_threshold,
                    )
                    if interrupted or self.player.barge_in_triggered:
                        self.interrupted = True
                        break
                else:
                    await asyncio.to_thread(self._speak_sapi_sync, text_chunk)
        finally:
            await prod_task
        return self.interrupted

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
