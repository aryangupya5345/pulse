"""Hands-free and Push-to-Talk voice interaction channel for Pulse."""

from __future__ import annotations

import asyncio
import re
from typing import Any

from rich.console import Console

from pulse.config import RuntimeMode
from pulse.core.agent import PulseEngine
from pulse.security.policy import ActionTier
from pulse.voice.audio import play_chime, record_utterance_vad
from pulse.voice.stt import IndianAccentSTT
from pulse.voice.tts import IndianAccentTTS

_YES_WORDS = {
    "yes",
    "yeah",
    "yep",
    "yup",
    "ok",
    "okay",
    "sure",
    "confirm",
    "confirmed",
    "approve",
    "approved",
    "proceed",
    "go ahead",
    "do it",
    "haan",
    "ha",
    "han",
    "kar do",
    "theek hai",
}
_NO_WORDS = {
    "no",
    "nope",
    "nah",
    "cancel",
    "stop",
    "deny",
    "denied",
    "abort",
    "dont",
    "don't",
    "nahi",
    "mat karo",
    "ruk",
}


def parse_voice_confirmation(transcript: str) -> bool | None:
    """Interpret Indian English / Hinglish yes/no voice confirmation."""
    cleaned = re.sub(r"[^\w\s']", "", transcript.lower()).strip()
    if not cleaned:
        return None
    words = cleaned.split()
    yes_tokens = ("yes", "yeah", "haan", "confirm", "approve", "ok", "okay", "sure")
    no_tokens = ("no", "nope", "cancel", "stop", "deny", "nahi")
    if cleaned in _YES_WORDS or any(w in words for w in yes_tokens):
        return True
    if cleaned in _NO_WORDS or any(w in words for w in no_tokens):
        return False
    return None


def strip_wake_phrase(transcript: str, wake_phrases: list[str]) -> tuple[bool, str]:
    """Detect and remove a leading wake phrase (e.g., 'Hey Pulse open notepad')."""
    lowered = transcript.strip().lower()
    for phrase in sorted(wake_phrases, key=len, reverse=True):
        p = phrase.lower().strip()
        if lowered == p:
            return True, ""
        if lowered.startswith(p):
            rest = transcript.strip()[len(phrase) :].lstrip(" ,.:;-")
            return True, rest
    return False, transcript.strip()


class VoiceChannel:
    """Runs Push-to-Talk or continuous hands-free voice turns against PulseEngine."""

    def __init__(
        self,
        engine: PulseEngine,
        console: Console | None = None,
    ) -> None:
        self.engine = engine
        self.console = console or Console()
        self.stt = IndianAccentSTT(
            http_client=engine.http_client,
            vault=engine.vault,
            voice_cfg=engine.settings.voice,
            providers_cfg=engine.providers_cfg,
        )
        self.tts = IndianAccentTTS(engine.settings.voice)

    async def _voice_approval_cb(
        self, tool_name: str, _reason: str, _tier: ActionTier, args: dict[str, Any]
    ) -> bool:
        target = args.get("target") or args.get("path") or args.get("command") or tool_name
        prompt = f"Confirm {tool_name} on {str(target)[:40]}? Say yes or no."
        self.console.print(f"[yellow]{prompt}[/yellow]")
        await self.tts.speak(prompt)
        await asyncio.to_thread(play_chime, 720.0, 0.06)
        wav = await record_utterance_vad(
            sample_rate=self.engine.settings.voice.sample_rate,
            silence_duration_ms=700,
            max_record_s=5.0,
            no_speech_timeout_s=5.0,
        )
        if not wav:
            await self.tts.speak("Cancelled.")
            return False
        stt_res = await self.stt.transcribe(wav)
        self.console.print(f"[dim]Heard confirmation: {stt_res.text}[/dim]")
        decision = parse_voice_confirmation(stt_res.text)
        if decision is True:
            return True
        await self.tts.speak("Cancelled.")
        return False

    async def run_once(
        self,
        *,
        session_id: str = "voice",
        mode: RuntimeMode | None = None,
        require_wake: bool = False,
    ) -> bool:
        """Listen for one utterance, transcribe, execute, and speak reply."""
        self.tts.stop()
        await asyncio.to_thread(play_chime, 880.0, 0.07)
        self.console.print("[cyan]Listening...[/cyan]")

        wav = await record_utterance_vad(
            sample_rate=self.engine.settings.voice.sample_rate,
            silence_duration_ms=self.engine.settings.voice.silence_duration_ms,
            max_record_s=self.engine.settings.voice.max_record_seconds,
            no_speech_timeout_s=7.0,
        )
        if not wav:
            return False

        stt_res = await self.stt.transcribe(wav)
        spoken = stt_res.text.strip()
        if not spoken:
            return False

        if require_wake:
            woke, remainder = strip_wake_phrase(spoken, self.engine.settings.voice.wake_phrases)
            if not woke:
                return False
            spoken = remainder
            if not spoken:
                await self.tts.speak("Yes?")
                return await self.run_once(session_id=session_id, mode=mode, require_wake=False)

        self.console.print(
            f"[bold green]you ({stt_res.provider}, {stt_res.latency_ms:.0f}ms)>[/bold green] "
            f"{spoken}"
        )
        if spoken.lower() in {"stop", "exit", "bye", "quit", "goodbye"}:
            await self.tts.speak("Okay, bye.")
            raise KeyboardInterrupt

        resp = await self.engine.run_turn(
            spoken,
            session_id=session_id,
            channel="voice",
            mode=mode,
            approval_cb=self._voice_approval_cb,
        )
        self.console.print(
            f"[bold cyan]pulse>[/bold cyan] {resp.reply} "
            f"[dim]({resp.provider}, {resp.latency_ms:.0f}ms)[/dim]"
        )
        await self.tts.speak(resp.reply)
        return True

    async def run_hands_free(
        self,
        *,
        session_id: str = "voice",
        mode: RuntimeMode | None = None,
        require_wake: bool = False,
    ) -> None:
        """Continuous hands-free loop until user says stop/bye or presses Ctrl+C."""
        self.console.print(
            "[bold cyan]Pulse Hands-Free Voice active.[/bold cyan] "
            "Say 'bye' or press Ctrl+C to stop."
        )
        while True:
            try:
                await self.run_once(
                    session_id=session_id,
                    mode=mode,
                    require_wake=require_wake,
                )
            except KeyboardInterrupt:
                break
            except Exception as exc:
                self.console.print(f"[red]Voice turn error:[/red] {exc}")
                await asyncio.sleep(0.5)
