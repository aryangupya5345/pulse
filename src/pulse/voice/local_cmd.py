"""Persistent zero-API local grammar recognizer for instant (<80ms) Tier 0 voice commands.

Uses Windows System.Speech with a strict closed-vocabulary Choices grammar and a high
confidence threshold so unambiguous single commands ('minimize', 'mute', 'new tab',
'open youtube in brave') execute locally without waiting for cloud audio STT.
Everything else falls through seamlessly to the Indian-accent cloud STT waterfall.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from pulse.core.tier0 import Tier0Executor

# Exact closed set of crisp single-intent commands eligible for instant local recognition.
_BASE_LOCAL_COMMANDS: tuple[str, ...] = (
    "minimize",
    "maximize",
    "restore",
    "minimize this window",
    "maximize this window",
    "close this window",
    "show desktop",
    "minimize all",
    "mute",
    "unmute",
    "volume up",
    "volume down",
    "brightness up",
    "brightness down",
    "dark mode",
    "light mode",
    "lock screen",
    "pause",
    "resume",
    "forward ten seconds",
    "backward ten seconds",
    "fullscreen",
    "exit fullscreen",
    "captions",
    "next episode",
    "new tab",
    "close tab",
    "reopen tab",
    "next tab",
    "previous tab",
    "refresh",
    "reload page",
    "go back",
    "go forward",
    "scroll down",
    "scroll up",
    "page down",
    "page up",
    "scroll to top",
    "scroll to bottom",
    "zoom in",
    "zoom out",
    "reset zoom",
    "close photo",
    "undo",
    "redo",
    "select all",
    "switch app",
    "snap left",
    "snap right",
    "take a screenshot",
    "what time is it",
    "what is the date",
    "open youtube in brave",
    "open youtube in chrome",
    "open youtube in edge",
    "open google in brave",
    "open google in chrome",
    "open github in brave",
    "open github in chrome",
    "open brave",
    "open chrome",
    "open edge",
    "open notepad",
    "open calculator",
    "open settings",
    "open file explorer",
    "open whatsapp",
    "minimize brave",
    "minimize chrome",
    "minimize edge",
    "minimize notepad",
    "minimize whatsapp",
    "maximize brave",
    "maximize chrome",
    "maximize notepad",
)

# Normalize spoken number word variants returned by SAPI grammar.
_PHRASE_CANONICAL: dict[str, str] = {
    "forward ten seconds": "forward 10 seconds",
    "backward ten seconds": "backward 10 seconds",
}

_WORKER_PS_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$phrases = $env:PULSE_LOCAL_CMDS -split '\|'
$rec = New-Object System.Speech.Recognition.SpeechRecognitionEngine
$choices = New-Object System.Speech.Recognition.Choices @($phrases)
$gb = New-Object System.Speech.Recognition.GrammarBuilder($choices)
$rec.LoadGrammar((New-Object System.Speech.Recognition.Grammar($gb)))
$rec.EndSilenceTimeout = [TimeSpan]::FromMilliseconds(200)
[Console]::Out.WriteLine("READY")
[Console]::Out.Flush()
while ($true) {
    $line = [Console]::In.ReadLine()
    if ($null -eq $line -or $line -eq "QUIT") { break }
    $path = $line.Trim()
    if (-not (Test-Path -LiteralPath $path)) {
        [Console]::Out.WriteLine("NONE")
        [Console]::Out.Flush()
        continue
    }
    try {
        $rec.SetInputToWaveFile($path)
        $res = $rec.Recognize()
        $rec.SetInputToNull()
        if ($null -ne $res) {
            $inv = [System.Globalization.CultureInfo]::InvariantCulture
            $conf = [string]::Format($inv, "{0:0.000}", $res.Confidence)
            [Console]::Out.WriteLine("HIT|$conf|" + $res.Text)
        } else {
            [Console]::Out.WriteLine("NONE")
        }
    } catch {
        [Console]::Out.WriteLine("NONE")
    }
    [Console]::Out.Flush()
}
$rec.Dispose()
"""


class LocalFastCommandRecognizer:
    """Resident Windows System.Speech closed-grammar matcher for instant Tier 0 voice commands."""

    def __init__(
        self,
        *,
        min_confidence: float = 0.78,
        max_wav_bytes: int = 120_000,  # ~3.75s of 16kHz 16-bit mono PCM
        extra_phrases: tuple[str, ...] = (),
    ) -> None:
        self._min_confidence = min_confidence
        self._max_wav_bytes = max_wav_bytes
        self._phrases = tuple(dict.fromkeys([*_BASE_LOCAL_COMMANDS, *extra_phrases]))
        self._tier0 = Tier0Executor()
        self._proc: subprocess.Popen[str] | None = None
        self._lock = threading.Lock()
        self._available = os.name == "nt"
        self._ready = False

    def _ensure_started_sync(self) -> bool:
        if not self._available:
            return False
        if self._proc is not None and self._proc.poll() is None and self._ready:
            return True
        try:
            env = dict(os.environ)
            env["PULSE_LOCAL_CMDS"] = "|".join(self._phrases)
            proc = subprocess.Popen(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _WORKER_PS_SCRIPT],
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                bufsize=1,
            )
            if proc.stdout is None:
                proc.kill()
                return False
            first = proc.stdout.readline().strip()
            if first != "READY":
                proc.kill()
                self._available = False
                return False
            self._proc = proc
            self._ready = True
            return True
        except Exception:
            self._available = False
            return False

    def warmup_sync(self) -> bool:
        """Pre-start the resident recognizer worker so the first voice command is instant."""
        with self._lock:
            return self._ensure_started_sync()

    async def warmup(self) -> bool:
        """Async wrapper to pre-warm the local command worker in the background."""
        return await asyncio.to_thread(self.warmup_sync)

    def match_wav_sync(
        self,
        wav_bytes: bytes,
        *,
        media_playing: bool = False,
        media_min_confidence: float = 0.86,
    ) -> tuple[str, float, float] | None:
        """Try local closed-grammar recognition on short WAV bytes.

        Raises confidence threshold automatically while speakers play music/video.
        Returns (canonical_command_text, confidence, latency_ms) or None on miss.
        """
        if not self._available or not wav_bytes or len(wav_bytes) > self._max_wav_bytes:
            return None
        required_conf = (
            max(self._min_confidence, media_min_confidence)
            if media_playing
            else self._min_confidence
        )
        t0 = time.perf_counter()
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
                tmp.write(wav_bytes)
                tmp_path = Path(tmp.name)

            with self._lock:
                if not self._ensure_started_sync():
                    return None
                proc = self._proc
                if proc is None or proc.stdin is None or proc.stdout is None:
                    return None
                proc.stdin.write(f"{tmp_path}\n")
                proc.stdin.flush()
                reply = proc.stdout.readline().strip()

            if not reply.startswith("HIT|"):
                return None
            parts = reply.split("|", 2)
            if len(parts) != 3:
                return None
            conf = float(parts[1])
            if conf < required_conf:
                return None
            raw_text = parts[2].strip().lower()
            canonical = _PHRASE_CANONICAL.get(raw_text, raw_text)
            if self._tier0.match(canonical) is None:
                return None
            return canonical, conf, round((time.perf_counter() - t0) * 1000.0, 1)
        except Exception:
            return None
        finally:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)

    async def match_wav(
        self,
        wav_bytes: bytes,
        *,
        media_playing: bool = False,
        media_min_confidence: float = 0.86,
    ) -> tuple[str, float, float] | None:
        """Async wrapper returning (command_text, confidence, latency_ms) or None."""
        return await asyncio.to_thread(
            self.match_wav_sync,
            wav_bytes,
            media_playing=media_playing,
            media_min_confidence=media_min_confidence,
        )

    def close(self) -> None:
        """Terminate the resident worker cleanly."""
        with self._lock:
            proc = self._proc
            self._proc = None
            self._ready = False
        if proc is not None and proc.poll() is None:
            try:
                if proc.stdin is not None:
                    proc.stdin.write("QUIT\n")
                    proc.stdin.flush()
                proc.wait(timeout=1.5)
            except Exception:
                proc.kill()
