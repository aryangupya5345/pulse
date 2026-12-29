"""Media-aware voice DSP: CoreAudio render peak meter, voice-band filter, and far-field AGC."""

from __future__ import annotations

import math
import os
import threading
import time
from typing import Any, ClassVar

import numpy as np

_PEAK_CACHE_TTL_S = 0.08
_peak_lock = threading.Lock()
_peak_cache: tuple[float, float] = (0.0, 0.0)


def _read_speaker_peak_com() -> float:
    """Read live Windows default speaker render peak [0.0..1.0] via IAudioMeterInformation."""
    from ctypes import POINTER, c_float, c_int, c_uint, c_void_p

    import comtypes

    ct: Any = comtypes
    guid_cls: Any = ct.GUID
    commethod: Any = ct.COMMETHOD
    hresult: Any = ct.HRESULT
    iunknown: Any = ct.IUnknown
    clsctx_all: Any = ct.CLSCTX_ALL

    class IMMDevice(iunknown):  # type: ignore[misc]
        _iid_ = guid_cls("{D666063F-1587-4E43-81F1-B948E807363F}")
        _methods_: ClassVar[list[Any]] = [
            commethod(
                [],
                hresult,
                "Activate",
                (["in"], POINTER(guid_cls), "iid"),
                (["in"], c_uint, "dwClsCtx"),
                (["in"], c_void_p, "pActivationParams"),
                (["out"], POINTER(POINTER(iunknown)), "ppInterface"),
            )
        ]

    class IMMDeviceEnumerator(iunknown):  # type: ignore[misc]
        _iid_ = guid_cls("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
        _methods_: ClassVar[list[Any]] = [
            commethod(
                [],
                hresult,
                "EnumAudioEndpoints",
                (["in"], c_int, "dataFlow"),
                (["in"], c_uint, "dwStateMask"),
                (["out"], POINTER(c_void_p), "ppDevices"),
            ),
            commethod(
                [],
                hresult,
                "GetDefaultAudioEndpoint",
                (["in"], c_int, "dataFlow"),
                (["in"], c_int, "role"),
                (["out"], POINTER(POINTER(IMMDevice)), "ppEndpoint"),
            ),
        ]

    class IAudioMeterInformation(iunknown):  # type: ignore[misc]
        _iid_ = guid_cls("{C02216F6-8C67-4B5B-9D00-D008E73E0064}")
        _methods_: ClassVar[list[Any]] = [
            commethod([], hresult, "GetPeakValue", (["out"], POINTER(c_float), "pfPeak")),
        ]

    ct.CoInitialize()
    try:
        enum: Any = ct.CoCreateInstance(
            guid_cls("{BCDE0395-E52F-467C-8E3D-C4579291692E}"),
            IMMDeviceEnumerator,
            clsctx_all,
        )
        dev: Any = enum.GetDefaultAudioEndpoint(0, 1)  # eRender, eMultimedia
        unk: Any = dev.Activate(IAudioMeterInformation._iid_, clsctx_all, None)
        meter: Any = unk.QueryInterface(IAudioMeterInformation)
        return max(0.0, min(1.0, float(meter.GetPeakValue())))
    finally:
        ct.CoUninitialize()


def get_speaker_output_peak(*, max_age_s: float = _PEAK_CACHE_TTL_S) -> float:
    """Return cached live speaker output peak in [0.0, 1.0] (0.0 off-Windows or on error)."""
    global _peak_cache
    if os.name != "nt":
        return 0.0
    now = time.monotonic()
    with _peak_lock:
        ts, val = _peak_cache
        if now - ts < max_age_s:
            return val
    try:
        peak = _read_speaker_peak_com()
    except Exception:
        peak = 0.0
    with _peak_lock:
        _peak_cache = (now, peak)
    return peak


def is_media_playing(threshold: float = 0.015) -> bool:
    """Return True when Windows speakers are actively outputting music/video audio."""
    return get_speaker_output_peak() >= threshold


def apply_voice_bandpass(
    samples_f32: np.ndarray[Any, Any],
    sample_rate: int,
    *,
    low_hz: float = 110.0,
    high_hz: float = 4200.0,
    media_playing: bool = False,
) -> np.ndarray[Any, Any]:
    """Smooth FFT voice-band filter stripping bass rumble, speaker boom, and hiss."""
    n = samples_f32.size
    if n < 256:
        return samples_f32
    # Tighten low cutoff slightly during active media playback to reject music bass.
    lo = 155.0 if media_playing else low_hz
    hi = 3800.0 if media_playing else high_hz

    freqs = np.fft.rfftfreq(n, d=1.0 / float(sample_rate))
    spec = np.fft.rfft(samples_f32)

    # Smooth cosine-tapered band mask to avoid ringing artifacts.
    mask = np.ones_like(freqs, dtype=np.float32)
    low_edge = max(20.0, lo * 0.55)
    low_band = (freqs > low_edge) & (freqs < lo)
    mask[freqs <= low_edge] = 0.05
    if np.any(low_band):
        t = (freqs[low_band] - low_edge) / max(1.0, lo - low_edge)
        mask[low_band] = (0.05 + 0.95 * 0.5 * (1.0 - np.cos(np.pi * t))).astype(np.float32)

    high_edge = min(sample_rate * 0.49, hi * 1.35)
    high_band = (freqs > hi) & (freqs < high_edge)
    mask[freqs >= high_edge] = 0.12
    if np.any(high_band):
        t = (freqs[high_band] - hi) / max(1.0, high_edge - hi)
        mask[high_band] = (0.12 + 0.88 * 0.5 * (1.0 + np.cos(np.pi * t))).astype(np.float32)

    filtered: np.ndarray[Any, Any] = np.fft.irfft(spec * mask, n=n).astype(np.float32)
    return filtered


def apply_far_field_agc(
    samples_f32: np.ndarray[Any, Any],
    sample_rate: int,
    *,
    target_rms: float = 0.11,
    min_active_rms: float = 0.00025,
    max_gain: float = 18.0,
) -> np.ndarray[Any, Any]:
    """Boost quiet far-field voice smoothly using active-frame RMS and tanh soft limiting."""
    n = samples_f32.size
    if n == 0:
        return samples_f32

    frame_len = max(160, int(sample_rate * 0.04))
    n_frames = n // frame_len
    if n_frames >= 2:
        trimmed = samples_f32[: n_frames * frame_len].reshape(n_frames, frame_len)
        frame_rms = np.sqrt(np.mean(trimmed * trimmed, axis=1) + 1e-12)
        active_rms = float(np.percentile(frame_rms, 90))
    else:
        active_rms = float(math.sqrt(float(np.mean(samples_f32 * samples_f32)) + 1e-12))

    # Avoid amplifying pure dead silence / muted-mic noise floor.
    if active_rms < min_active_rms:
        return samples_f32

    # Leave already-loud near-field speech mostly untouched (no attenuation under 0.9x).
    gain = min(max_gain, target_rms / active_rms)
    if gain <= 1.05:
        return samples_f32

    boosted = samples_f32 * np.float32(gain)
    # Soft limiter preventing hard digital clipping on sudden plosives.
    limited: np.ndarray[Any, Any] = np.tanh(boosted * 1.15).astype(np.float32) / np.float32(1.15)
    return limited


def enhance_speech_pcm16(
    pcm_int16: np.ndarray[Any, Any],
    sample_rate: int = 16000,
    *,
    media_playing: bool = False,
    enable_agc: bool = True,
    enable_bandpass: bool = True,
) -> np.ndarray[Any, Any]:
    """Clean & normalize captured 16-bit mono PCM for far-field & media-background accuracy."""
    if pcm_int16.size == 0:
        return pcm_int16
    arr = pcm_int16.astype(np.float32) / np.float32(32768.0)
    # Remove any DC offset from cheap laptop mic preamps.
    arr = arr - np.float32(np.mean(arr))
    if enable_bandpass:
        arr = apply_voice_bandpass(arr, sample_rate, media_playing=media_playing)
    if enable_agc:
        arr = apply_far_field_agc(arr, sample_rate)
    out: np.ndarray[Any, Any] = np.clip(np.round(arr * 32767.0), -32768, 32767).astype(np.int16)
    return out
