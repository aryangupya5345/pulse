"""Microphone VAD recording, device-safe resampling, chimes, and barge-in playback."""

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


def resample_pcm16(
    pcm_int16: np.ndarray[Any, Any], src_rate: int, dst_rate: int
) -> np.ndarray[Any, Any]:
    """Resample 1-D int16 mono PCM cleanly when output hardware rejects src_rate."""
    if src_rate == dst_rate or pcm_int16.size == 0:
        return pcm_int16
    ratio = dst_rate / float(src_rate)
    new_len = max(1, round(len(pcm_int16) * ratio))
    x_old = np.linspace(0.0, 1.0, len(pcm_int16), endpoint=False)
    x_new = np.linspace(0.0, 1.0, new_len, endpoint=False)
    interpolated = np.interp(x_new, x_old, pcm_int16.astype(np.float32))
    out: np.ndarray[Any, Any] = np.clip(np.round(interpolated), -32768, 32767).astype(np.int16)
    return out


def resolve_output_rate(preferred_rate: int = 24000) -> int:
    """Return preferred_rate if supported by default speaker/Bluetooth, else device default."""
    try:
        import sounddevice as sd

        try:
            sd.check_output_settings(samplerate=preferred_rate, channels=1, dtype="int16")
            return preferred_rate
        except Exception:
            dev_info = sd.query_devices(kind="output")
            if isinstance(dev_info, dict) and "default_samplerate" in dev_info:
                return int(float(dev_info["default_samplerate"]))
    except Exception:
        pass
    return preferred_rate


def play_chime(freq_hz: float = 880.0, duration_s: float = 0.065) -> None:
    """Play a soft short chime on the active output device."""
    try:
        import sounddevice as sd

        rate = resolve_output_rate(24000)
        n = int(rate * duration_s)
        t = np.linspace(0.0, duration_s, n, endpoint=False, dtype=np.float32)
        envelope = np.sin(np.pi * t / duration_s).astype(np.float32)
        tone = (0.14 * envelope * np.sin(2.0 * np.pi * freq_hz * t)).astype(np.float32)
        sd.play(tone, samplerate=rate, blocking=True)
    except Exception:
        return


class AudioPlayer:
    """Interruptible PCM player with optional live mic barge-in detection."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stop_flag = threading.Event()
        self._barge_in_triggered = threading.Event()
        self._is_playing = False

    @property
    def is_playing(self) -> bool:
        return self._is_playing

    @property
    def barge_in_triggered(self) -> bool:
        return self._barge_in_triggered.is_set()

    def stop(self) -> None:
        """Immediately halt any ongoing playback."""
        self._stop_flag.set()
        try:
            import sounddevice as sd

            sd.stop()
        except Exception:
            pass

    def play_pcm_sync(
        self,
        pcm_int16: np.ndarray[Any, Any],
        sample_rate: int = 24000,
        *,
        enable_barge_in: bool = False,
        barge_in_threshold: float = 0.065,
    ) -> bool:
        """Play int16 mono PCM; returns True if interrupted by user barge-in or stop()."""
        import sounddevice as sd

        self._stop_flag.clear()
        self._barge_in_triggered.clear()
        out_rate = resolve_output_rate(sample_rate)
        ready_pcm = resample_pcm16(pcm_int16, sample_rate, out_rate)

        watcher_stop = threading.Event()
        watcher_thread: threading.Thread | None = None
        if enable_barge_in:
            watcher_thread = threading.Thread(
                target=self._watch_mic_barge_in,
                args=(watcher_stop, barge_in_threshold),
                daemon=True,
            )
            watcher_thread.start()

        with self._lock:
            self._is_playing = True
            try:
                sd.play(ready_pcm, samplerate=out_rate, blocking=False)
                duration_s = len(ready_pcm) / float(out_rate)
                deadline = time.monotonic() + duration_s + 0.12
                while time.monotonic() < deadline and not self._stop_flag.is_set():
                    stream = sd.get_stream()
                    if stream is not None and not stream.active:
                        break
                    time.sleep(0.025)
                if self._stop_flag.is_set():
                    sd.stop()
                return self._stop_flag.is_set()
            finally:
                watcher_stop.set()
                if watcher_thread is not None:
                    watcher_thread.join(timeout=0.3)
                self._is_playing = False

    def _watch_mic_barge_in(self, stop_watch: threading.Event, threshold: float) -> None:
        """Listen quietly for sustained human speech (~200ms) above speaker bleed."""
        try:
            import sounddevice as sd

            block_size = 800  # 50ms at 16kHz
            loud_streak = 0
            # Grace period avoids catching speaker start transient
            time.sleep(0.25)
            if stop_watch.is_set():
                return
            with sd.InputStream(
                samplerate=16000, channels=1, dtype="int16", blocksize=block_size
            ) as mic:
                while not stop_watch.is_set() and not self._stop_flag.is_set():
                    chunk, _ = mic.read(block_size)
                    rms = compute_rms(chunk[:, 0])
                    if rms >= threshold:
                        loud_streak += 1
                        if loud_streak >= 4:  # >= 200ms sustained speech
                            self._barge_in_triggered.set()
                            self.stop()
                            return
                    else:
                        loud_streak = 0
        except Exception:
            return


def record_utterance_vad_sync(
    *,
    sample_rate: int = 16000,
    silence_duration_ms: int = 600,
    max_record_s: float = 15.0,
    no_speech_timeout_s: float = 6.0,
    stop_event: threading.Event | None = None,
) -> bytes | None:
    """Record a single spoken utterance using adaptive RMS voice activity detection."""
    import sounddevice as sd

    block_ms = 50
    block_size = int(sample_rate * block_ms / 1000)
    pre_roll_blocks = 6  # 300ms pre-roll preserves initial consonants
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

            if len(noise_samples) < 3:
                noise_samples.append(rms)
                ring_pre.append(mono)
                continue

            noise_floor = sum(noise_samples) / len(noise_samples)
            threshold = max(0.011, noise_floor * 2.6)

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
                if rms < threshold * 0.78:
                    silent_blocks += 1
                    if silent_blocks >= silence_blocks_needed:
                        break
                else:
                    silent_blocks = 0

    if not captured:
        return None
    full = np.concatenate(captured)
    if len(full) < int(sample_rate * 0.25):
        return None
    return encode_wav_bytes(full, sample_rate=sample_rate)


async def record_utterance_vad(
    *,
    sample_rate: int = 16000,
    silence_duration_ms: int = 600,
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
