"""Microphone VAD recording, device-safe resampling, chimes, and barge-in playback."""

from __future__ import annotations

import asyncio
import io
import math
import threading
import time
import wave
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import numpy as np


@dataclass(slots=True)
class RecordingResult:
    """Outcome of a VAD microphone capture attempt with diagnostics."""

    wav_bytes: bytes | None
    peak_rms: float
    noise_floor: float
    device_rate: int
    media_playing: bool = False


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
    """Resample 1-D int16 mono PCM cleanly when hardware sample rate differs."""
    if src_rate == dst_rate or pcm_int16.size == 0:
        return pcm_int16
    ratio = dst_rate / float(src_rate)
    new_len = max(1, round(len(pcm_int16) * ratio))
    x_old = np.linspace(0.0, 1.0, len(pcm_int16), endpoint=False)
    x_new = np.linspace(0.0, 1.0, new_len, endpoint=False)
    interpolated = np.interp(x_new, x_old, pcm_int16.astype(np.float32))
    out: np.ndarray[Any, Any] = np.clip(np.round(interpolated), -32768, 32767).astype(np.int16)
    return out


_RATE_CACHE_TTL_S = 15.0
_in_rate_cache: dict[tuple[int | str | None, int], tuple[float, int]] = {}
_out_rate_cache: dict[int, tuple[float, int]] = {}


def resolve_input_rate(device: int | str | None = None, preferred_rate: int = 16000) -> int:
    """Return preferred_rate if supported by input device, else device default (15s TTL)."""
    key = (device, preferred_rate)
    now = time.monotonic()
    cached = _in_rate_cache.get(key)
    if cached is not None and cached[0] > now:
        return cached[1]
    resolved = preferred_rate
    try:
        import sounddevice as sd

        try:
            sd.check_input_settings(
                device=device, samplerate=preferred_rate, channels=1, dtype="int16"
            )
            resolved = preferred_rate
        except Exception:
            dev_info = sd.query_devices(device=device, kind="input")
            if isinstance(dev_info, dict) and "default_samplerate" in dev_info:
                resolved = int(float(dev_info["default_samplerate"]))
    except Exception:
        pass
    _in_rate_cache[key] = (now + _RATE_CACHE_TTL_S, resolved)
    return resolved


def resolve_output_rate(preferred_rate: int = 24000) -> int:
    """Return preferred_rate if supported by default speaker/Bluetooth, else default (15s TTL)."""
    now = time.monotonic()
    cached = _out_rate_cache.get(preferred_rate)
    if cached is not None and cached[0] > now:
        return cached[1]
    resolved = preferred_rate
    try:
        import sounddevice as sd

        try:
            sd.check_output_settings(samplerate=preferred_rate, channels=1, dtype="int16")
            resolved = preferred_rate
        except Exception:
            dev_info = sd.query_devices(kind="output")
            if isinstance(dev_info, dict) and "default_samplerate" in dev_info:
                resolved = int(float(dev_info["default_samplerate"]))
    except Exception:
        pass
    _out_rate_cache[preferred_rate] = (now + _RATE_CACHE_TTL_S, resolved)
    return resolved


def play_chime(freq_hz: float = 880.0, duration_s: float = 0.045) -> None:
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
        input_device: int | str | None = None,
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
                args=(watcher_stop, barge_in_threshold, input_device),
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

    def _watch_mic_barge_in(
        self,
        stop_watch: threading.Event,
        threshold: float,
        input_device: int | str | None = None,
    ) -> None:
        """Listen during TTS for sustained speech (~150ms) above adaptive speaker bleed."""
        try:
            import sounddevice as sd

            in_rate = resolve_input_rate(input_device, 16000)
            block_size = int(in_rate * 0.05)
            loud_streak = 0
            bleed_samples: list[float] = []
            # Skip initial speaker start transient, then sample brief bleed baseline.
            time.sleep(0.15)
            if stop_watch.is_set():
                return
            with sd.InputStream(
                device=input_device,
                samplerate=in_rate,
                channels=1,
                dtype="int16",
                blocksize=block_size,
            ) as mic:
                while not stop_watch.is_set() and not self._stop_flag.is_set():
                    chunk, _ = mic.read(block_size)
                    rms = compute_rms(chunk[:, 0])
                    if len(bleed_samples) < 4:
                        bleed_samples.append(rms)
                        continue
                    bleed_avg = sum(bleed_samples) / len(bleed_samples)
                    effective_threshold = max(threshold, bleed_avg * 2.4)
                    if rms >= effective_threshold:
                        loud_streak += 1
                        if loud_streak >= 3:
                            self._barge_in_triggered.set()
                            self.stop()
                            return
                    else:
                        loud_streak = 0
                        bleed_samples.append(rms)
                        if len(bleed_samples) > 10:
                            bleed_samples.pop(0)
        except Exception:
            return


def record_utterance_vad_detailed_sync(
    *,
    device: int | str | None = None,
    sample_rate: int = 16000,
    min_rms_threshold: float = 0.0025,
    far_field_min_rms: float = 0.00055,
    media_min_rms: float = 0.0022,
    media_peak_threshold: float = 0.015,
    enable_agc: bool = True,
    enable_bandpass: bool = True,
    silence_duration_ms: int = 750,
    fast_silence_duration_ms: int | None = None,
    max_record_s: float = 15.0,
    no_speech_timeout_s: float = 6.0,
    stop_event: threading.Event | None = None,
) -> RecordingResult:
    """Record speech with media-aware adaptive VAD, voice-band filtering, and far-field AGC."""
    import sounddevice as sd

    from pulse.voice.audio_dsp import enhance_speech_pcm16, get_speaker_output_peak

    in_rate = resolve_input_rate(device, sample_rate)
    block_ms = 50
    block_size = int(in_rate * block_ms / 1000)
    pre_roll_blocks = 6
    silence_blocks_needed = max(4, int(silence_duration_ms / block_ms))
    fast_silence_blocks = (
        max(4, int(fast_silence_duration_ms / block_ms))
        if fast_silence_duration_ms is not None
        else silence_blocks_needed
    )
    short_utterance_blocks = int(1800 / block_ms)  # < 1.8s => crisp single command

    ring_pre: list[np.ndarray[Any, Any]] = []
    captured: list[np.ndarray[Any, Any]] = []
    noise_samples: list[float] = []
    speech_started = False
    speech_blocks = 0
    silent_blocks = 0
    peak_rms = 0.0
    noise_floor = 0.0
    media_active = get_speaker_output_peak() >= media_peak_threshold
    saw_media = media_active
    block_idx = 0
    t_start = time.monotonic()

    with sd.InputStream(
        device=device, samplerate=in_rate, channels=1, dtype="int16", blocksize=block_size
    ) as stream:
        while True:
            if stop_event is not None and stop_event.is_set():
                break
            elapsed = time.monotonic() - t_start
            if elapsed >= max_record_s:
                break
            if not speech_started and elapsed >= no_speech_timeout_s:
                return RecordingResult(
                    wav_bytes=None,
                    peak_rms=peak_rms,
                    noise_floor=noise_floor,
                    device_rate=in_rate,
                    media_playing=saw_media,
                )

            chunk, _overflow = stream.read(block_size)
            mono = chunk[:, 0].copy()
            rms = compute_rms(mono)
            peak_rms = max(peak_rms, rms)
            block_idx += 1

            # Poll Windows speaker output peak every ~150ms (cached, <0.3ms).
            if block_idx % 3 == 0:
                media_active = get_speaker_output_peak() >= media_peak_threshold
                if media_active:
                    saw_media = True

            if len(noise_samples) < 2:
                noise_samples.append(rms)
                ring_pre.append(mono)
                continue

            noise_floor = sum(noise_samples) / len(noise_samples)
            if media_active:
                threshold = max(media_min_rms, min(noise_floor * 3.0, 0.05))
            else:
                base_floor = min(min_rms_threshold, far_field_min_rms)
                threshold = max(base_floor, min(noise_floor * 2.5, 0.04))

            if not speech_started:
                ring_pre.append(mono)
                if len(ring_pre) > pre_roll_blocks:
                    ring_pre.pop(0)
                if rms >= threshold:
                    speech_started = True
                    speech_blocks = 1
                    captured.extend(ring_pre)
                    silent_blocks = 0
                else:
                    noise_samples.append(rms)
                    if len(noise_samples) > 12:
                        noise_samples.pop(0)
            else:
                captured.append(mono)
                speech_blocks += 1
                if rms < threshold * 0.78:
                    silent_blocks += 1
                    needed = (
                        fast_silence_blocks
                        if speech_blocks < short_utterance_blocks
                        else silence_blocks_needed
                    )
                    if silent_blocks >= needed:
                        break
                else:
                    silent_blocks = 0

    if not captured:
        return RecordingResult(
            wav_bytes=None,
            peak_rms=peak_rms,
            noise_floor=noise_floor,
            device_rate=in_rate,
            media_playing=saw_media,
        )
    full = np.concatenate(captured)
    if in_rate != sample_rate:
        full = resample_pcm16(full, in_rate, sample_rate)
    if len(full) < int(sample_rate * 0.22):
        return RecordingResult(
            wav_bytes=None,
            peak_rms=peak_rms,
            noise_floor=noise_floor,
            device_rate=in_rate,
            media_playing=saw_media,
        )
    if enable_agc or enable_bandpass:
        full = enhance_speech_pcm16(
            full,
            sample_rate=sample_rate,
            media_playing=saw_media,
            enable_agc=enable_agc,
            enable_bandpass=enable_bandpass,
        )
    return RecordingResult(
        wav_bytes=encode_wav_bytes(full, sample_rate=sample_rate),
        peak_rms=peak_rms,
        noise_floor=noise_floor,
        device_rate=in_rate,
        media_playing=saw_media,
    )


def record_fixed_window_sync(
    duration_s: float = 4.0,
    *,
    device: int | str | None = None,
    target_rate: int = 16000,
    on_level: Callable[[float], None] | None = None,
) -> tuple[bytes, float, int]:
    """Record duration_s unconditionally for mic diagnostics: (wav, peak_rms, dev_rate)."""
    import sounddevice as sd

    in_rate = resolve_input_rate(device, target_rate)
    block_size = int(in_rate * 0.1)
    steps = max(1, round(duration_s / 0.1))
    frames: list[np.ndarray[Any, Any]] = []
    peak = 0.0

    with sd.InputStream(
        device=device, samplerate=in_rate, channels=1, dtype="int16", blocksize=block_size
    ) as stream:
        for _ in range(steps):
            chunk, _ = stream.read(block_size)
            mono = chunk[:, 0].copy()
            frames.append(mono)
            rms = compute_rms(mono)
            peak = max(peak, rms)
            if on_level is not None:
                on_level(rms)

    full = np.concatenate(frames)
    if in_rate != target_rate:
        full = resample_pcm16(full, in_rate, target_rate)
    return encode_wav_bytes(full, sample_rate=target_rate), peak, in_rate


async def record_utterance_vad_detailed(
    *,
    device: int | str | None = None,
    sample_rate: int = 16000,
    min_rms_threshold: float = 0.0025,
    far_field_min_rms: float = 0.00055,
    media_min_rms: float = 0.0022,
    media_peak_threshold: float = 0.015,
    enable_agc: bool = True,
    enable_bandpass: bool = True,
    silence_duration_ms: int = 750,
    fast_silence_duration_ms: int | None = None,
    max_record_s: float = 15.0,
    no_speech_timeout_s: float = 6.0,
    stop_event: threading.Event | None = None,
) -> RecordingResult:
    """Async wrapper returning RecordingResult with peak RMS & media diagnostics."""
    return await asyncio.to_thread(
        record_utterance_vad_detailed_sync,
        device=device,
        sample_rate=sample_rate,
        min_rms_threshold=min_rms_threshold,
        far_field_min_rms=far_field_min_rms,
        media_min_rms=media_min_rms,
        media_peak_threshold=media_peak_threshold,
        enable_agc=enable_agc,
        enable_bandpass=enable_bandpass,
        silence_duration_ms=silence_duration_ms,
        fast_silence_duration_ms=fast_silence_duration_ms,
        max_record_s=max_record_s,
        no_speech_timeout_s=no_speech_timeout_s,
        stop_event=stop_event,
    )


async def record_utterance_vad(
    *,
    device: int | str | None = None,
    sample_rate: int = 16000,
    min_rms_threshold: float = 0.0025,
    silence_duration_ms: int = 750,
    fast_silence_duration_ms: int | None = None,
    max_record_s: float = 15.0,
    no_speech_timeout_s: float = 6.0,
    stop_event: threading.Event | None = None,
) -> bytes | None:
    """Async wrapper returning captured WAV bytes or None."""
    res = await record_utterance_vad_detailed(
        device=device,
        sample_rate=sample_rate,
        min_rms_threshold=min_rms_threshold,
        silence_duration_ms=silence_duration_ms,
        fast_silence_duration_ms=fast_silence_duration_ms,
        max_record_s=max_record_s,
        no_speech_timeout_s=no_speech_timeout_s,
        stop_event=stop_event,
    )
    return res.wav_bytes
