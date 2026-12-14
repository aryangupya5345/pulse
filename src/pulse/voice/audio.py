"""Microphone VAD recording, WAV encoding, audio chimes, and interruptible playback."""

from __future__ import annotations

import asyncio
import io
import math
import threading
import time
import wave
from typing import Any

import numpy as np


def encode_wav_bytes(samples_int16: np.ndarray[Any, Any], sample_rate: int = 16000) -> bytes:
    """Encode a 1-D int16 numpy array into in-memory WAV bytes."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(samples_int16.astype(np.int16).tobytes())
    return buf.getvalue()


def compute_rms(samples: np.ndarray[Any, Any]) -> float:
    """Compute normalized RMS energy in [0.0, 1.0] for float32 or int16 audio."""
    if samples.size == 0:
        return 0.0
    arr = samples.astype(np.float32)
    if np.issubdtype(samples.dtype, np.integer):
        arr = arr / 32768.0
    return float(math.sqrt(float(np.mean(arr * arr))))


def play_chime(freq_hz: float = 880.0, duration_s: float = 0.075, sample_rate: int = 24000) -> None:
    """Play a soft short chime so hands-free states are audible without screen glance."""
    try:
        import sounddevice as sd

        n = int(sample_rate * duration_s)
        t = np.linspace(0.0, duration_s, n, endpoint=False, dtype=np.float32)
        envelope = np.sin(np.pi * t / duration_s).astype(np.float32)
        tone = (0.14 * envelope * np.sin(2.0 * np.pi * freq_hz * t)).astype(np.float32)
        sd.play(tone, samplerate=sample_rate, blocking=True)
    except Exception:
        return


class AudioPlayer:
    """Interruptible PCM audio player supporting instant voice barge-in."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stop_flag = threading.Event()
        self._is_playing = False

    @property
    def is_playing(self) -> bool:
        return self._is_playing

    def stop(self) -> None:
        """Immediately halt any ongoing playback."""
        self._stop_flag.set()
        try:
            import sounddevice as sd

            sd.stop()
        except Exception:
            pass

    def play_pcm_sync(self, pcm_int16: np.ndarray[Any, Any], sample_rate: int = 24000) -> None:
        """Play int16 mono PCM synchronously while allowing instant stop() interruption."""
        import sounddevice as sd

        self._stop_flag.clear()
        with self._lock:
            self._is_playing = True
            try:
                sd.play(pcm_int16, samplerate=sample_rate, blocking=False)
                duration_s = len(pcm_int16) / float(sample_rate)
                deadline = time.monotonic() + duration_s + 0.1
                while time.monotonic() < deadline and not self._stop_flag.is_set():
                    stream = sd.get_stream()
                    if stream is not None and not stream.active:
                        break
                    time.sleep(0.03)
                if self._stop_flag.is_set():
                    sd.stop()
            finally:
                self._is_playing = False


def record_utterance_vad_sync(
    *,
    sample_rate: int = 16000,
    silence_duration_ms: int = 850,
    max_record_s: float = 15.0,
    no_speech_timeout_s: float = 6.0,
    stop_event: threading.Event | None = None,
) -> bytes | None:
    """Record a single spoken utterance using adaptive RMS voice activity detection."""
    import sounddevice as sd

    block_ms = 50
    block_size = int(sample_rate * block_ms / 1000)
    pre_roll_blocks = 6  # keep 300ms before speech onset so first syllable isn't clipped
    silence_blocks_needed = max(4, int(silence_duration_ms / block_ms))

    ring_pre: list[np.ndarray[Any, Any]] = []
    captured: list[np.ndarray[Any, Any]] = []
    noise_samples: list[float] = []
    speech_started = False
    silent_blocks = 0
    t_start = time.monotonic()

    with sd.InputStream(
        samplerate=sample_rate, channels=1, dtype="int16", blocksize=block_size
    ) as stream:
        while True:
            if stop_event is not None and stop_event.is_set():
                break
            elapsed = time.monotonic() - t_start
            if elapsed >= max_record_s:
                break
            if not speech_started and elapsed >= no_speech_timeout_s:
                return None

            chunk, _overflow = stream.read(block_size)
            mono = chunk[:, 0].copy()
            rms = compute_rms(mono)

            if len(noise_samples) < 4:
                noise_samples.append(rms)
                ring_pre.append(mono)
                continue

            noise_floor = sum(noise_samples) / len(noise_samples)
            threshold = max(0.012, noise_floor * 2.8)

            if not speech_started:
                ring_pre.append(mono)
                if len(ring_pre) > pre_roll_blocks:
                    ring_pre.pop(0)
                if rms >= threshold:
                    speech_started = True
                    captured.extend(ring_pre)
                    silent_blocks = 0
                else:
                    noise_samples.append(rms)
                    if len(noise_samples) > 12:
                        noise_samples.pop(0)
            else:
                captured.append(mono)
                if rms < threshold * 0.75:
                    silent_blocks += 1
                    if silent_blocks >= silence_blocks_needed:
                        break
                else:
                    silent_blocks = 0

    if not captured:
        return None
    full = np.concatenate(captured)
    if len(full) < int(sample_rate * 0.2):
        return None
    return encode_wav_bytes(full, sample_rate=sample_rate)


async def record_utterance_vad(
    *,
    sample_rate: int = 16000,
    silence_duration_ms: int = 850,
    max_record_s: float = 15.0,
    no_speech_timeout_s: float = 6.0,
    stop_event: threading.Event | None = None,
) -> bytes | None:
    """Async wrapper around record_utterance_vad_sync."""
    return await asyncio.to_thread(
        record_utterance_vad_sync,
        sample_rate=sample_rate,
        silence_duration_ms=silence_duration_ms,
        max_record_s=max_record_s,
        no_speech_timeout_s=no_speech_timeout_s,
        stop_event=stop_event,
    )
