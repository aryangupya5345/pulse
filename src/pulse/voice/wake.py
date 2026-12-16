"""Zero-API local Windows System.Speech wake-phrase detector ('Hey Pulse' / 'Pulse')."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os


def _build_wake_ps_script() -> str:
    return r"""
Add-Type -AssemblyName System.Speech
$phrases = $env:PULSE_WAKE_PHRASES -split '\|'
$rec = New-Object System.Speech.Recognition.SpeechRecognitionEngine
$choices = New-Object System.Speech.Recognition.Choices @($phrases)
$gb = New-Object System.Speech.Recognition.GrammarBuilder($choices)
$rec.LoadGrammar((New-Object System.Speech.Recognition.Grammar($gb)))
$rec.SetInputToDefaultAudioDevice()
while ($true) {
    $res = $rec.Recognize()
    if ($null -ne $res -and $res.Confidence -ge 0.55) {
        Write-Output ("WAKE:" + $res.Text)
        break
    }
}
$rec.Dispose()
"""


async def wait_for_local_wake_phrase(
    wake_phrases: list[str],
    timeout_s: float | None = None,
) -> str | None:
    """Wait locally for a spoken wake phrase with ZERO cloud API calls.

    Returns the recognized phrase, or None if timed out / unavailable.
    """
    phrases = [p.strip() for p in wake_phrases if p.strip()]
    if not phrases:
        return None

    env = dict(os.environ)
    env["PULSE_WAKE_PHRASES"] = "|".join(phrases)
    proc = await asyncio.create_subprocess_exec(
        "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        _build_wake_ps_script(),
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        stdout_b, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
        out = stdout_b.decode("utf-8", errors="ignore").strip()
        for line in out.splitlines():
            if line.startswith("WAKE:"):
                return line[5:].strip()
        return None
    except (TimeoutError, asyncio.CancelledError):
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        return None
    except Exception:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        return None


_ = json
