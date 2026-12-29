"""Active two-way Indian-accent voice channel with streaming TTS, wake gate, and barge-in."""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
from collections.abc import AsyncIterator
from typing import Any

from rich.console import Console

from pulse.config import RuntimeMode
from pulse.core.agent import PulseEngine
from pulse.core.intent_gate import IntentVerdict, classify_utterance, strip_ignore_marker
from pulse.core.schemas import StreamEvent
from pulse.security.policy import ActionTier
from pulse.voice.audio import play_chime, record_utterance_vad, record_utterance_vad_detailed
from pulse.voice.local_cmd import LocalFastCommandRecognizer
from pulse.voice.stt import IndianAccentSTT
from pulse.voice.tts import IndianAccentTTS, pop_complete_sentences
from pulse.voice.wake import wait_for_local_wake_phrase

_TIER0_SPOKEN_MAP: dict[str, str] = {
    "win:minimize": "Minimized.",
    "win:maximize": "Maximized.",
    "win:restore": "Restored.",
    "win:focus": "Switched.",
    "win:close": "Closed.",
    "win:snap_left": "Snapped.",
    "win:snap_right": "Snapped.",
    "win:minimize_all": "Desktop.",
    "win:new_tab": "New tab.",
    "win:close_tab": "Closed tab.",
    "win:reopen_tab": "Restored.",
    "win:next_tab": "Next tab.",
    "win:prev_tab": "Previous tab.",
    "win:refresh": "Refreshed.",
    "win:go_back": "Done.",
    "win:go_forward": "Done.",
    "win:scroll_down": "Scrolled down.",
    "win:scroll_up": "Scrolled up.",
    "win:page_down": "Scrolled down.",
    "win:page_up": "Scrolled up.",
    "win:scroll_top": "Done.",
    "win:scroll_bottom": "Done.",
    "win:zoom_in": "Zoomed in.",
    "win:zoom_out": "Zoomed out.",
    "win:zoom_reset": "Zoom reset.",
    "win:press_escape": "Closed.",
    "win:undo": "Undone.",
    "win:redo": "Redone.",
    "win:select_all": "Done.",
    "win:switch_app": "Switched app.",
    "win:screenshot_save": "Saved.",
    "sys:volume_mute": "Muted.",
    "sys:volume_unmute": "Unmuted.",
    "sys:volume_up": "Done.",
    "sys:volume_down": "Done.",
    "sys:brightness_up": "Done.",
    "sys:brightness_down": "Done.",
    "sys:theme_dark": "Dark mode.",
    "sys:theme_light": "Light mode.",
    "sys:lock": "Locked.",
    "media:play_pause": "Done.",
    "media:fullscreen": "Fullscreen.",
    "media:exit_fullscreen": "Done.",
    "media:mute_video": "Muted.",
    "media:captions_toggle": "Done.",
    "media:next_episode": "Skipped.",
    "media:speed_up": "Done.",
    "media:speed_down": "Done.",
    "media:forward_10": "Done.",
    "media:backward_10": "Done.",
}


def short_spoken_for_tier0(command: str, full_reply: str) -> str:
    """Return ultra-short cache-friendly spoken feedback for instant Tier 0 commands."""
    if command in _TIER0_SPOKEN_MAP:
        return _TIER0_SPOKEN_MAP[command]
    if command.startswith(("open_url:", "open_app:")):
        if "not found" in full_reply.lower() or "could not" in full_reply.lower():
            return full_reply
        return "Opened."
    if command.startswith("ctx_search:"):
        return "Searched."
    if command.startswith("ctx_type:"):
        return "Typed."
    if command.startswith("win:"):
        parts = command.split(":", 2)
        base = f"win:{parts[1]}"
        if "no open window" in full_reply.lower() or "no active" in full_reply.lower():
            return full_reply
        return _TIER0_SPOKEN_MAP.get(base, "Done.")
    if command.startswith(("sys:volume_set:", "sys:brightness_set:")):
        return "Done."
    return full_reply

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
    "haanji",
    "bilkul",
    "kar do",
    "theek hai",
    "thik hai",
    "chalo",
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
    "na",
    "mat karo",
    "rehne do",
    "band karo",
    "ruk",
}


def parse_voice_confirmation(transcript: str) -> bool | None:
    """Interpret Indian English / Hinglish yes/no voice confirmation."""
    cleaned = re.sub(r"[^\w\s']", "", transcript.lower()).strip()
    if not cleaned:
        return None
    words = cleaned.split()
    yes_tokens = (
        "yes",
        "yeah",
        "yep",
        "haan",
        "haanji",
        "bilkul",
        "confirm",
        "approve",
        "ok",
        "okay",
        "sure",
    )
    no_tokens = ("no", "nope", "cancel", "stop", "deny", "nahi", "mat")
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
    """Runs Push-to-Talk or active conversational voice turns against PulseEngine."""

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
        self.local_cmd = LocalFastCommandRecognizer()
        self._flat_mic_warned = False
        self._warmup_tasks: list[asyncio.Task[Any]] = []
        self._last_interaction_at = 0.0

    async def _preconnect_cloud_tls(self) -> None:
        with contextlib.suppress(Exception):
            await self.engine.http_client.head(
                "https://generativelanguage.googleapis.com", timeout=4.0
            )

    def start_background_warmup(self) -> None:
        """Pre-warm TLS socket, local command recognizer, and cached TTS phrases in background."""
        if self._warmup_tasks:
            return
        self._warmup_tasks = [
            asyncio.create_task(self._preconnect_cloud_tls()),
            asyncio.create_task(self.local_cmd.warmup()),
            asyncio.create_task(self.tts.warm_common_phrases()),
        ]

    async def _execute_tier0_fast(
        self,
        command: str,
        spoken: str,
        *,
        stt_provider: str,
        stt_ms: float,
    ) -> bool:
        """Execute instant Tier 0 action immediately, then play cached short confirmation."""
        t0 = time.perf_counter()
        if command == "unload_local":
            unloaded = await self.engine.unload_local_models()
            reply = (
                f"Unloaded local model(s): {', '.join(unloaded)}"
                if unloaded
                else "No local Ollama models loaded."
            )
        else:
            reply = await asyncio.to_thread(self.engine.tier0.execute_sync, command)
        exec_ms = (time.perf_counter() - t0) * 1000.0
        self._last_interaction_at = time.monotonic()
        display_spoken = (
            "type [redacted]"
            if command.startswith("ctx_type:") and "protected field" in reply.lower()
            else spoken
        )
        self.console.print(
            f"[bold green]you ({stt_provider}, {stt_ms:.0f}ms)>[/bold green] {display_spoken}"
        )
        self.console.print(
            f"[bold cyan]pulse>[/bold cyan] {reply} [dim](local-tier0, {exec_ms:.0f}ms)[/dim]"
        )
        spoken_ack = short_spoken_for_tier0(command, reply)
        await self.tts.speak(spoken_ack)
        return self.tts.interrupted

    async def _voice_approval_cb(
        self, tool_name: str, _reason: str, _tier: ActionTier, args: dict[str, Any]
    ) -> bool:
        target = (
            args.get("action")
            or args.get("target")
            or args.get("path")
            or args.get("src")
            or args.get("recipient")
            or args.get("site")
            or args.get("command")
            or args.get("text")
            or tool_name
        )
        prompt = f"Sensitive action: {tool_name} ({str(target)[:45]}). Confirm yes or no?"
        self.console.print(f"[yellow]{prompt}[/yellow]")
        await self.tts.speak(prompt, allow_barge_in=False)
        await asyncio.to_thread(play_chime, 720.0, 0.06)
        wav = await record_utterance_vad(
            device=self.engine.settings.voice.input_device,
            sample_rate=self.engine.settings.voice.sample_rate,
            min_rms_threshold=self.engine.settings.voice.vad_min_rms,
            silence_duration_ms=550,
            max_record_s=4.5,
            no_speech_timeout_s=5.0,
        )
        if not wav:
            await self.tts.speak("Cancelled.", allow_barge_in=False)
            return False
        stt_res = await self.stt.transcribe(wav)
        self.console.print(f"[dim]Heard confirmation: {stt_res.text}[/dim]")
        decision = parse_voice_confirmation(stt_res.text)
        if decision is True:
            return True
        await self.tts.speak("Cancelled.", allow_barge_in=False)
        return False

    async def _stream_and_speak(
        self,
        spoken: str,
        *,
        session_id: str,
        mode: RuntimeMode | None,
    ) -> bool:
        """Stream LLM tokens and start speaking sentence-by-sentence with prefetch.

        Returns True if user interrupted via barge-in.
        """
        sentence_queue: asyncio.Queue[str | None] = asyncio.Queue()
        collected_reply: list[str] = []
        meta_seen: StreamEvent | None = None

        async def sentence_iter() -> AsyncIterator[str]:
            while True:
                item = await sentence_queue.get()
                if item is None:
                    break
                yield item

        async def consume_engine() -> None:
            nonlocal meta_seen
            buf = ""
            try:
                async for ev in self.engine.stream_turn(
                    spoken,
                    session_id=session_id,
                    channel="voice",
                    mode=mode,
                    approval_cb=self._voice_approval_cb,
                ):
                    if ev.type == "meta":
                        meta_seen = ev
                    elif ev.type == "tool_start":
                        self.console.print(
                            f"[dim yellow]Running {ev.tool_name}...[/dim yellow]"
                        )
                    elif ev.type == "token":
                        collected_reply.append(ev.delta)
                        buf += ev.delta
                        ready, buf = pop_complete_sentences(buf)
                        for s in ready:
                            await sentence_queue.put(s)
                    elif ev.type == "done":
                        if buf.strip():
                            await sentence_queue.put(buf.strip())
                            buf = ""
                        prov = ev.provider or (meta_seen.provider if meta_seen else "")
                        ms = f"{ev.latency_ms:.0f}ms" if ev.latency_ms is not None else ""
                        reply_txt = "".join(collected_reply).strip()
                        self.console.print(
                            f"[bold cyan]pulse>[/bold cyan] {reply_txt} "
                            f"[dim]({prov}, {ms})[/dim]"
                        )
                    elif ev.type == "error":
                        msg = ev.error or "Sorry, something went wrong."
                        self.console.print(f"[red]Error:[/red] {msg}")
                        await sentence_queue.put("Sorry, an error occurred.")
            finally:
                await sentence_queue.put(None)

        engine_task = asyncio.create_task(consume_engine())
        interrupted = await self.tts.speak_stream(sentence_iter())
        if interrupted and not engine_task.done():
            engine_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await engine_task
        elif not engine_task.done():
            await engine_task
        return interrupted

    async def run_once(
        self,
        *,
        session_id: str = "voice",
        mode: RuntimeMode | None = None,
        require_wake: bool = False,
        no_speech_timeout_s: float = 7.0,
        play_listen_chime: bool = True,
    ) -> tuple[bool, bool]:
        """Listen for one utterance, transcribe, execute, and stream-speak reply.

        Returns (handled_turn, interrupted_by_barge_in).
        """
        self.tts.stop()
        chime_task: asyncio.Task[None] | None = None
        if play_listen_chime:
            chime_task = asyncio.create_task(asyncio.to_thread(play_chime, 880.0, 0.04))
        self.console.print("[cyan]Listening...[/cyan]")

        vcfg = self.engine.settings.voice
        rec = await record_utterance_vad_detailed(
            device=vcfg.input_device,
            sample_rate=vcfg.sample_rate,
            min_rms_threshold=vcfg.vad_min_rms,
            far_field_min_rms=vcfg.far_field_vad_min_rms,
            media_min_rms=vcfg.media_vad_min_rms,
            media_peak_threshold=vcfg.media_peak_threshold,
            enable_agc=vcfg.far_field_agc,
            enable_bandpass=vcfg.media_echo_suppression,
            silence_duration_ms=vcfg.silence_duration_ms,
            fast_silence_duration_ms=vcfg.fast_silence_duration_ms,
            max_record_s=vcfg.max_record_seconds,
            no_speech_timeout_s=no_speech_timeout_s,
        )
        if chime_task is not None and not chime_task.done():
            with contextlib.suppress(Exception):
                await chime_task
        if not rec.wav_bytes:
            if rec.peak_rms <= 0.00005 and not self._flat_mic_warned:
                self._flat_mic_warned = True
                self.console.print(
                    "[yellow]Mic signal is flat (RMS<=0.00005). Check Lenovo F4 mic-mute key, "
                    "Windows input volume, or try `pulse audio-devices`.[/yellow]"
                )
            return False, False
        self._flat_mic_warned = False
        wav = rec.wav_bytes

        # Ultra-fast zero-API local closed-grammar check (stricter confidence while media plays).
        if not require_wake:
            local_hit = await self.local_cmd.match_wav(
                wav,
                media_playing=rec.media_playing,
                media_min_confidence=vcfg.media_local_cmd_confidence,
            )
            if local_hit is not None:
                local_text, _conf, local_ms = local_hit
                local_tier0 = self.engine.tier0.match(local_text)
                if local_tier0 is not None:
                    interrupted = await self._execute_tier0_fast(
                        local_tier0,
                        local_text,
                        stt_provider="local-cmd",
                        stt_ms=local_ms,
                    )
                    if interrupted:
                        self.console.print("[dim yellow](interrupted — listening)[/dim yellow]")
                    return True, interrupted

        stt_res = await self.stt.transcribe(
            wav,
            media_playing=rec.media_playing,
            gossip_filter=vcfg.gossip_filter,
        )
        ignored_by_stt, spoken = strip_ignore_marker(stt_res.text)
        if ignored_by_stt or not spoken:
            if ignored_by_stt and stt_res.text.strip():
                self.console.print("[dim](ignored ambient talk / media audio)[/dim]")
            return False, False

        if require_wake:
            woke, remainder = strip_wake_phrase(spoken, vcfg.wake_phrases)
            if not woke:
                return False, False
            spoken = remainder
            if not spoken:
                self._last_interaction_at = time.monotonic()
                await self.tts.speak("Yes?")
                return await self.run_once(
                    session_id=session_id,
                    mode=mode,
                    require_wake=False,
                    no_speech_timeout_s=6.0,
                    play_listen_chime=True,
                )

        # Automatic command vs gossip / side-conversation gate (instant, 0ms).
        in_followup = (
            (time.monotonic() - self._last_interaction_at) <= vcfg.active_followup_seconds
            if self._last_interaction_at > 0
            else False
        )
        if vcfg.gossip_filter:
            verdict = classify_utterance(
                spoken,
                in_followup_window=in_followup,
                media_playing=rec.media_playing,
                wake_phrases=vcfg.wake_phrases,
                tier0=self.engine.tier0,
            )
            if verdict == IntentVerdict.AMBIENT_IGNORE:
                self.console.print(f"[dim](ignored side-talk: {spoken[:60]})[/dim]")
                return False, False

        # Fast-path Tier 0 even when recognized via cloud STT (runs before TTS, uses cached ack).
        lowered = spoken.lower().strip(".!? ")
        if lowered in {"stop", "exit", "bye", "quit", "goodbye", "stop listening", "band karo"}:
            self.console.print(
                f"[bold green]you ({stt_res.provider}, {stt_res.latency_ms:.0f}ms)>[/bold green] "
                f"{spoken}"
            )
            await self.tts.speak("Okay, bye.", allow_barge_in=False)
            raise KeyboardInterrupt

        tier0_cmd = self.engine.tier0.match(spoken)
        if tier0_cmd is not None:
            interrupted = await self._execute_tier0_fast(
                tier0_cmd,
                spoken,
                stt_provider=stt_res.provider,
                stt_ms=stt_res.latency_ms,
            )
            if interrupted:
                self.console.print("[dim yellow](interrupted — listening)[/dim yellow]")
            return True, interrupted

        self._last_interaction_at = time.monotonic()
        self.console.print(
            f"[bold green]you ({stt_res.provider}, {stt_res.latency_ms:.0f}ms)>[/bold green] "
            f"{spoken}"
        )
        interrupted = await self._stream_and_speak(
            spoken, session_id=session_id, mode=mode
        )
        self._last_interaction_at = time.monotonic()
        if interrupted:
            self.console.print("[dim yellow](interrupted — listening)[/dim yellow]")
        return True, interrupted

    async def run_hands_free(
        self,
        *,
        session_id: str = "voice",
        mode: RuntimeMode | None = None,
        require_wake: bool = False,
    ) -> None:
        """Active conversational loop with local wake gate and 12s follow-up window."""
        followup_window = self.engine.settings.voice.active_followup_seconds
        wake_phrases = self.engine.settings.voice.wake_phrases
        active_until = 0.0 if require_wake else float("inf")

        self.start_background_warmup()
        self.console.print(
            "[bold cyan]Pulse Active Voice ready.[/bold cyan] "
            + (
                f"Say '{wake_phrases[0]}' to start (0-API local wake). Say 'bye' to exit."
                if require_wake
                else "Speak naturally—follow-ups stay active. Say 'bye' to exit."
            )
        )

        try:
            while True:
                try:
                    now = time.monotonic()
                    if require_wake and now > active_until:
                        self.console.print(
                            f"[dim]Standby (say '{wake_phrases[0]}' or Ctrl+C)...[/dim]"
                        )
                        heard_wake = await wait_for_local_wake_phrase(wake_phrases)
                        if heard_wake is None:
                            # Fallback to short VAD wake check if System.Speech unavailable
                            handled, interrupted = await self.run_once(
                                session_id=session_id,
                                mode=mode,
                                require_wake=True,
                                no_speech_timeout_s=8.0,
                                play_listen_chime=False,
                            )
                            if handled:
                                active_until = time.monotonic() + followup_window
                            continue

                        await asyncio.to_thread(play_chime, 920.0, 0.045)
                        active_until = time.monotonic() + followup_window

                    handled, interrupted = await self.run_once(
                        session_id=session_id,
                        mode=mode,
                        require_wake=False,
                        no_speech_timeout_s=followup_window if require_wake else 8.0,
                        play_listen_chime=not require_wake or now <= active_until,
                    )
                    if handled:
                        active_until = time.monotonic() + followup_window
                        if interrupted:
                            # Barge-in: immediately loop back with chime skipped for instant reply
                            continue
                    elif require_wake:
                        # Active follow-up window expired silently
                        active_until = 0.0
                        await asyncio.to_thread(play_chime, 520.0, 0.05)
                except KeyboardInterrupt:
                    break
                except Exception as exc:
                    self.console.print(f"[red]Voice turn error:[/red] {exc}")
                    await asyncio.sleep(0.3)
        finally:
            for t in self._warmup_tasks:
                if not t.done():
                    t.cancel()
            self._warmup_tasks.clear()
            self.local_cmd.close()
