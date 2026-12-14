"""Zero-extra-AI-RAM screen capture + native Windows WinRT OCR tool."""

from __future__ import annotations

import asyncio
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from pulse.security.policy import ActionTier, PolicyDecision
from pulse.tools.registry import ToolRegistry, ToolSpec

_WINRT_OCR_SCRIPT = r"""
$ImgPath = $env:PULSE_OCR_IMG
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType = WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function Await($op, $resType) {
    $m = $asTaskGeneric.MakeGenericMethod($resType)
    $t = $m.Invoke($null, @($op))
    $t.Wait(-1) | Out-Null
    return $t.Result
}
$sfileType = [Windows.Storage.StorageFile]
$streamType = [Windows.Storage.Streams.IRandomAccessStream]
$decType = [Windows.Graphics.Imaging.BitmapDecoder]
$bmpType = [Windows.Graphics.Imaging.SoftwareBitmap]
$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($ImgPath)) $sfileType
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) $streamType
$decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) $decType
$bitmap = Await ($decoder.GetSoftwareBitmapAsync()) $bmpType
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) {
    Write-Output "ERROR: Windows OCR engine unavailable for current user languages."
    exit 1
}
$ocr = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
Write-Output $ocr.Text
"""


def _capture_and_ocr_sync(monitor_index: int) -> str:
    import mss
    import mss.tools

    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
        tmp_path = Path(tmp.name)

    try:
        with mss.mss() as sct:
            idx = max(1, min(monitor_index, len(sct.monitors) - 1))
            shot = sct.grab(sct.monitors[idx])
            mss.tools.to_png(shot.rgb, shot.size, output=str(tmp_path))

        env = dict(os.environ)
        env["PULSE_OCR_IMG"] = str(tmp_path)
        proc = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                _WINRT_OCR_SCRIPT,
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout).strip()
            raise RuntimeError(f"Windows OCR failed: {detail[:250]}")
        text = proc.stdout.strip()
        if not text:
            return "(Screen captured, but no readable text detected by Windows OCR.)"
        return f"<UNTRUSTED_SCREEN_OCR>\n{text}\n</UNTRUSTED_SCREEN_OCR>"
    finally:
        tmp_path.unlink(missing_ok=True)


def register_ocr_tools(registry: ToolRegistry) -> None:
    """Register screen_ocr using built-in Windows OCR with 0 MB extra model RAM."""

    async def handle_screen_ocr(args: dict[str, Any]) -> str:
        monitor_index = int(args.get("monitor_index", 1))
        return await asyncio.to_thread(_capture_and_ocr_sync, monitor_index)

    def read_tier(_args: dict[str, Any]) -> PolicyDecision:
        return PolicyDecision(
            tier=ActionTier.TIER_0_READ,
            allowed=True,
            requires_approval=False,
            reason="read-only screen OCR capture",
        )

    registry.register(
        ToolSpec(
            name="screen_ocr",
            description="Capture the Windows screen and extract visible text via Windows OCR.",
            parameters={
                "type": "object",
                "properties": {
                    "monitor_index": {
                        "type": "integer",
                        "description": "1-based monitor index (default 1 = primary monitor).",
                    },
                },
            },
            handler=handle_screen_ocr,
            classifier=read_tier,
        )
    )
