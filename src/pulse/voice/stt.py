"""Indian-accent optimized STT waterfall (Deepgram en-IN -> Sarvam -> Groq -> Gemini -> local)."""

from __future__ import annotations

import asyncio
import base64
import io
import os
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel

from pulse.config import ProvidersConfig, VoiceConfig
from pulse.security.vault import SecretVault, resolve_gemini_keys


class STTResult(BaseModel):
    """Speech transcription output and provider metadata."""

    text: str
    provider: str
    latency_ms: float


def build_indian_vocab_prompt(vocab: list[str]) -> str:
    """Build bias prompt helping Whisper/Gemini recognize Indian English & Hinglish."""
    joined = ", ".join(vocab)
    return (
        "Indian English speaker (possibly mixing everyday Hindi words like haan, nahi, "
        "kar do, kya, batao, band karo) giving crisp PC assistant voice commands. "
        f"Common names and terms: {joined}."
    )


class IndianAccentSTT:
    """Transcribes WAV audio prioritizing Indian English accuracy and low latency."""

    def __init__(
        self,
        http_client: httpx.AsyncClient,
        vault: SecretVault,
        voice_cfg: VoiceConfig,
        providers_cfg: ProvidersConfig | None = None,
    ) -> None:
        self._client = http_client
        self._vault = vault
        self._cfg = voice_cfg
        self._providers_cfg = providers_cfg or ProvidersConfig()

    async def transcribe(
        self,
        wav_bytes: bytes,
        *,
        media_playing: bool = False,
        gossip_filter: bool = False,
    ) -> STTResult:
        """Transcribe WAV audio through the Indian-accent STT waterfall."""
        t0 = time.perf_counter()
        errors: list[str] = []

        # 1. Deepgram en-IN (dedicated Indian English model)
        dg_key = self._vault.get_secret("deepgram") or os.getenv("DEEPGRAM_API_KEY")
        if dg_key:
            try:
                text = await self._transcribe_deepgram(wav_bytes, dg_key)
                if text:
                    return STTResult(
                        text=text,
                        provider="deepgram-en-IN",
                        latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
                    )
            except Exception as exc:
                errors.append(f"deepgram: {exc}")

        # 2. Sarvam AI (Indian English & Hinglish specialist)
        sarvam_key = self._vault.get_secret("sarvam") or os.getenv("SARVAM_API_KEY")
        if sarvam_key:
            try:
                text = await self._transcribe_sarvam(wav_bytes, sarvam_key)
                if text:
                    return STTResult(
                        text=text,
                        provider="sarvam-saarika",
                        latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
                    )
            except Exception as exc:
                errors.append(f"sarvam: {exc}")

        # 3. Groq whisper-large-v3-turbo (ultra-fast + Indian vocab bias)
        groq_key = self._vault.get_secret("groq") or os.getenv("GROQ_API_KEY")
        if groq_key:
            try:
                text = await self._transcribe_groq(wav_bytes, groq_key)
                if text:
                    return STTResult(
                        text=text,
                        provider="groq-whisper-v3-turbo",
                        latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
                    )
            except Exception as exc:
                errors.append(f"groq: {exc}")

        # 4. Gemini native audio input (works Day 1 with user's single Gemini key!)
        gem_keys = self._resolve_gemini_keys()
        for gem_key in gem_keys:
            try:
                text = await self._transcribe_gemini(
                    wav_bytes,
                    gem_key,
                    media_playing=media_playing,
                    gossip_filter=gossip_filter,
                )
                if text:
                    return STTResult(
                        text=text,
                        provider="gemini-audio",
                        latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
                    )
            except Exception as exc:
                errors.append(f"gemini-audio: {exc}")

        # 5. Offline Windows Speech / optional faster-whisper fallback
        offline_text = await self._transcribe_offline_fallback(wav_bytes)
        if offline_text:
            return STTResult(
                text=offline_text,
                provider="offline-speech",
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
            )

        detail = "; ".join(errors) if errors else "no STT provider succeeded"
        raise RuntimeError(f"Voice transcription failed ({detail}).")

    def _resolve_gemini_keys(self) -> list[str]:
        return resolve_gemini_keys(self._vault, self._providers_cfg)

    async def _transcribe_deepgram(self, wav_bytes: bytes, api_key: str) -> str:
        resp = await self._client.post(
            "https://api.deepgram.com/v1/listen",
            params={"model": "nova-2", "language": "en-IN", "smart_format": "true"},
            headers={"Authorization": f"Token {api_key}", "Content-Type": "audio/wav"},
            content=wav_bytes,
            timeout=httpx.Timeout(12.0),
        )
        resp.raise_for_status()
        data = resp.json()
        alts = data["results"]["channels"][0]["alternatives"]
        return str(alts[0]["transcript"]).strip() if alts else ""

    async def _transcribe_sarvam(self, wav_bytes: bytes, api_key: str) -> str:
        resp = await self._client.post(
            "https://api.sarvam.ai/speech-to-text",
            headers={"api-subscription-key": api_key},
            files={"file": ("speech.wav", io.BytesIO(wav_bytes), "audio/wav")},
            data={"model": "saarika:v2", "language_code": "en-IN"},
            timeout=httpx.Timeout(12.0),
        )
        resp.raise_for_status()
        return str(resp.json().get("transcript", "")).strip()

    async def _transcribe_groq(self, wav_bytes: bytes, api_key: str) -> str:
        resp = await self._client.post(
            "https://api.groq.com/openai/v1/audio/transcriptions",
            headers={"Authorization": f"Bearer {api_key}"},
            files={"file": ("speech.wav", io.BytesIO(wav_bytes), "audio/wav")},
            data={
                "model": "whisper-large-v3-turbo",
                "language": "en",
                "prompt": build_indian_vocab_prompt(self._cfg.custom_vocab),
            },
            timeout=httpx.Timeout(12.0),
        )
        resp.raise_for_status()
        return str(resp.json().get("text", "")).strip()

    async def _transcribe_gemini(
        self,
        wav_bytes: bytes,
        api_key: str,
        *,
        media_playing: bool = False,
        gossip_filter: bool = False,
    ) -> str:
        b64 = base64.b64encode(wav_bytes).decode("ascii")
        vocab_hint = ", ".join(self._cfg.custom_vocab)
        instruction = (
            "Transcribe Indian English/Hinglish verbatim. "
            f"Terms: {vocab_hint}. Plain text only; empty if noise."
        )
        if gossip_filter or media_playing:
            instruction += (
                " Output ONLY [IGNORE] if the audio is music lyrics, video/TV dialogue, "
                "or casual side conversation/gossip between people NOT giving a command "
                "or asking a question to an AI assistant. Never ignore real commands "
                "(open, search, type, click, play, pause, minimize, volume, scroll, etc.)."
            )
        last_err: Exception | None = None
        # Prefer gemini-3.5-flash-lite (fastest verified audio STT) with 2.5-flash fallback.
        for model in ("gemini-3.5-flash-lite", "gemini-2.5-flash"):
            gen_cfg: dict[str, Any] = {"temperature": 0.0}
            if "2.5" in model:
                gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}
            payload: dict[str, Any] = {
                "contents": [
                    {
                        "role": "user",
                        "parts": [
                            {"text": instruction},
                            {"inlineData": {"mimeType": "audio/wav", "data": b64}},
                        ],
                    }
                ],
                "generationConfig": gen_cfg,
            }
            url = (
                f"https://generativelanguage.googleapis.com/v1beta/models/"
                f"{model}:generateContent"
            )
            try:
                resp = await self._client.post(
                    url,
                    headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                    json=payload,
                    timeout=httpx.Timeout(12.0),
                )
                resp.raise_for_status()
                data = resp.json()
                parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
                return "".join(
                    str(p.get("text", "")) for p in parts if isinstance(p, dict)
                ).strip()
            except Exception as exc:
                last_err = exc
                continue
        if last_err is not None:
            raise last_err
        return ""

    async def _transcribe_offline_fallback(self, wav_bytes: bytes) -> str:
        try:
            import faster_whisper  # type: ignore[import-not-found]

            def _run_fw() -> str:
                model = faster_whisper.WhisperModel("small", device="cpu", compute_type="int8")
                segments, _ = model.transcribe(
                    io.BytesIO(wav_bytes),
                    initial_prompt=build_indian_vocab_prompt(self._cfg.custom_vocab),
                )
                return " ".join(seg.text.strip() for seg in segments).strip()

            return await asyncio.to_thread(_run_fw)
        except Exception:
            pass

        return await asyncio.to_thread(_windows_sapi_transcribe_sync, wav_bytes)


def _windows_sapi_transcribe_sync(wav_bytes: bytes) -> str:
    """Zero-dependency Windows System.Speech offline fallback."""
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
        tmp.write(wav_bytes)
        tmp_path = Path(tmp.name)

    script = r"""
Add-Type -AssemblyName System.Speech
$rec = New-Object System.Speech.Recognition.SpeechRecognitionEngine
$rec.LoadGrammar((New-Object System.Speech.Recognition.DictationGrammar))
$rec.SetInputToWaveFile($env:PULSE_STT_WAV)
$res = $rec.Recognize()
if ($null -ne $res) { Write-Output $res.Text }
$rec.Dispose()
"""
    try:
        env = dict(os.environ)
        env["PULSE_STT_WAV"] = str(tmp_path)
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        return proc.stdout.strip() if proc.returncode == 0 else ""
    except Exception:
        return ""
    finally:
        tmp_path.unlink(missing_ok=True)
