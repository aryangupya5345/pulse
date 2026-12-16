"""Lightweight floating Spotlight-style Tkinter overlay (`Alt+Space`) for Pulse."""

from __future__ import annotations

import asyncio
import json
import queue
import threading
import tkinter as tk
from collections.abc import AsyncIterator
from typing import Any

from pulse.config import RuntimeMode
from pulse.core.agent import PulseEngine
from pulse.core.schemas import StreamEvent
from pulse.security.policy import ActionTier
from pulse.voice.audio import play_chime, record_utterance_vad_detailed
from pulse.voice.stt import IndianAccentSTT
from pulse.voice.tts import IndianAccentTTS, pop_complete_sentences


class PulseOverlayWindow:
    """Thread-safe floating command bar with live streaming, voice button, and [Y/N] gates."""

    def __init__(self, loop: asyncio.AbstractEventLoop, engine: PulseEngine) -> None:
        self._loop = loop
        self._engine = engine
        self._stt = IndianAccentSTT(
            http_client=engine.http_client,
            vault=engine.vault,
            voice_cfg=engine.settings.voice,
            providers_cfg=engine.providers_cfg,
        )
        self._tts = IndianAccentTTS(engine.settings.voice)
        self._ui_queue: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._approval_event: threading.Event | None = None
        self._approval_result = False
        self._mode = engine.settings.routing.default_mode
        self._visible = False

        self.root = tk.Tk()
        self.root.title("Pulse")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.configure(bg="#0F172A")

        width = 680
        screen_w = self.root.winfo_screenwidth()
        x = max(20, (screen_w - width) // 2)
        self.root.geometry(f"{width}x96+{x}+110")

        self._build_widgets()
        self.root.withdraw()
        self.root.after(40, self._poll_ui_queue)

    def _build_widgets(self) -> None:
        outer = tk.Frame(
            self.root, bg="#0F172A", highlightbackground="#38BDF8", highlightthickness=1
        )
        outer.pack(fill="both", expand=True, padx=1, pady=1)

        top_row = tk.Frame(outer, bg="#0F172A")
        top_row.pack(fill="x", padx=12, pady=(10, 6))

        self.mode_btn = tk.Button(
            top_row,
            text=self._mode.value.upper(),
            command=self._cycle_mode,
            bg="#1E293B",
            fg="#38BDF8",
            relief="flat",
            font=("Segoe UI", 9, "bold"),
            padx=8,
            pady=4,
            cursor="hand2",
        )
        self.mode_btn.pack(side="left", padx=(0, 8))

        self.entry = tk.Entry(
            top_row,
            bg="#1E293B",
            fg="#F8FAFC",
            insertbackground="#38BDF8",
            relief="flat",
            font=("Segoe UI", 13),
        )
        self.entry.pack(side="left", fill="x", expand=True, ipady=6, padx=(0, 8))
        self.entry.bind("<Return>", self._on_submit)
        self.entry.bind("<Escape>", lambda _e: self.hide())

        self.mic_btn = tk.Button(
            top_row,
            text="Mic",
            command=self.trigger_voice,
            bg="#0284C7",
            fg="#FFFFFF",
            relief="flat",
            font=("Segoe UI", 10, "bold"),
            padx=12,
            pady=5,
            cursor="hand2",
        )
        self.mic_btn.pack(side="right")

        self.status_lbl = tk.Label(
            outer,
            text="Alt+Space: toggle  •  Ctrl+Shift+Space: voice  •  Esc: hide",
            bg="#0F172A",
            fg="#94A3B8",
            anchor="w",
            font=("Segoe UI", 9),
        )
        self.status_lbl.pack(fill="x", padx=14, pady=(0, 6))

        self.output_box = tk.Text(
            outer,
            bg="#0B1220",
            fg="#E2E8F0",
            relief="flat",
            wrap="word",
            height=7,
            font=("Segoe UI", 10),
            padx=10,
            pady=8,
        )
        self.output_box.configure(state="disabled")

        self.approval_frame = tk.Frame(outer, bg="#422006")
        self.approval_lbl = tk.Label(
            self.approval_frame,
            text="",
            bg="#422006",
            fg="#FDE68A",
            anchor="w",
            font=("Segoe UI", 9, "bold"),
            wraplength=470,
            justify="left",
        )
        self.approval_lbl.pack(side="left", fill="x", expand=True, padx=10, pady=6)

        tk.Button(
            self.approval_frame,
            text="Deny (N)",
            command=lambda: self._resolve_approval(False),
            bg="#991B1B",
            fg="#FFFFFF",
            relief="flat",
            padx=10,
            pady=4,
        ).pack(side="right", padx=(4, 8), pady=5)

        tk.Button(
            self.approval_frame,
            text="Approve (Y)",
            command=lambda: self._resolve_approval(True),
            bg="#15803D",
            fg="#FFFFFF",
            relief="flat",
            padx=10,
            pady=4,
        ).pack(side="right", padx=4, pady=5)

    def _cycle_mode(self) -> None:
        order = [RuntimeMode.AUTO, RuntimeMode.LOCAL, RuntimeMode.CLOUD]
        idx = (order.index(self._mode) + 1) % len(order)
        self._mode = order[idx]
        self.mode_btn.configure(text=self._mode.value.upper())

    def toggle(self) -> None:
        self._ui_queue.put(("toggle", None))

    def show(self) -> None:
        self._ui_queue.put(("show", None))

    def hide(self) -> None:
        self._visible = False
        self.root.withdraw()

    def stop_voice(self) -> None:
        self._tts.stop()
        self._ui_queue.put(("status", "Stopped speaking."))

    def trigger_voice(self) -> None:
        self.show()
        asyncio.run_coroutine_threadsafe(self._run_voice_turn(), self._loop)

    def _on_submit(self, _event: tk.Event[tk.Entry]) -> None:
        prompt = self.entry.get().strip()
        if not prompt:
            return
        self.entry.delete(0, "end")
        self._prepare_output(f"You: {prompt}\n")
        asyncio.run_coroutine_threadsafe(self._run_text_turn(prompt, speak=False), self._loop)

    def _prepare_output(self, prefix: str) -> None:
        self.output_box.pack(fill="both", expand=True, padx=12, pady=(0, 10))
        self.root.geometry("680x290")
        self.output_box.configure(state="normal")
        self.output_box.delete("1.0", "end")
        self.output_box.insert("end", prefix)
        self.output_box.configure(state="disabled")

    def _append_output(self, text: str) -> None:
        self.output_box.configure(state="normal")
        self.output_box.insert("end", text)
        self.output_box.see("end")
        self.output_box.configure(state="disabled")

    def _resolve_approval(self, approved: bool) -> None:
        self._approval_result = approved
        self.approval_frame.pack_forget()
        if self._approval_event is not None:
            self._approval_event.set()

    async def _overlay_approval_cb(
        self, tool_name: str, reason: str, _tier: ActionTier, args: dict[str, Any]
    ) -> bool:
        ev = threading.Event()
        self._approval_event = ev
        self._approval_result = False
        summary = json.dumps(args, ensure_ascii=False)[:140]
        self._ui_queue.put(("show_approval", f"Allow {tool_name} ({reason})? {summary}"))
        await asyncio.to_thread(ev.wait, 60.0)
        return self._approval_result

    async def _run_voice_turn(self) -> None:
        self._tts.stop()
        self._ui_queue.put(("status", "Listening (speak now)..."))
        await asyncio.to_thread(play_chime, 880.0, 0.07)
        rec = await record_utterance_vad_detailed(
            device=self._engine.settings.voice.input_device,
            sample_rate=self._engine.settings.voice.sample_rate,
            min_rms_threshold=self._engine.settings.voice.vad_min_rms,
            silence_duration_ms=self._engine.settings.voice.silence_duration_ms,
            max_record_s=self._engine.settings.voice.max_record_seconds,
            no_speech_timeout_s=7.0,
        )
        if not rec.wav_bytes:
            msg = (
                "Mic muted/flat (check F4 mute or Windows mic)."
                if rec.peak_rms <= 0.00005
                else f"No speech above threshold (peak={rec.peak_rms:.4f})."
            )
            self._ui_queue.put(("status", msg))
            return
        wav = rec.wav_bytes
        self._ui_queue.put(("status", "Transcribing..."))
        try:
            res = await self._stt.transcribe(wav)
        except Exception as exc:
            self._ui_queue.put(("status", f"STT error: {exc}"))
            return
        if not res.text.strip():
            self._ui_queue.put(("status", "Heard silence."))
            return
        self._ui_queue.put(("prepare", f"You ({res.provider}): {res.text}\nPulse: "))
        await self._run_text_turn(res.text, speak=True)

    async def _run_text_turn(self, prompt: str, *, speak: bool) -> None:
        self._ui_queue.put(("status", "Thinking..."))
        meta_seen: StreamEvent | None = None
        sentence_queue: asyncio.Queue[str | None] = asyncio.Queue()

        async def sentence_iter() -> AsyncIterator[str]:
            while True:
                item = await sentence_queue.get()
                if item is None:
                    break
                yield item

        async def consume() -> None:
            nonlocal meta_seen
            buf = ""
            try:
                async for ev in self._engine.stream_turn(
                    prompt,
                    session_id="overlay",
                    channel="overlay",
                    mode=self._mode,
                    approval_cb=self._overlay_approval_cb,
                ):
                    if ev.type == "meta":
                        meta_seen = ev
                    elif ev.type == "token":
                        self._ui_queue.put(("append", ev.delta))
                        if speak:
                            buf += ev.delta
                            ready, buf = pop_complete_sentences(buf)
                            for s in ready:
                                await sentence_queue.put(s)
                    elif ev.type == "tool_start":
                        self._ui_queue.put(("status", f"Running {ev.tool_name}..."))
                    elif ev.type == "done":
                        if speak and buf.strip():
                            await sentence_queue.put(buf.strip())
                            buf = ""
                        prov = ev.provider or (meta_seen.provider if meta_seen else "")
                        ms = f"{ev.latency_ms:.0f}ms" if ev.latency_ms is not None else ""
                        self._ui_queue.put(("status", f"Done • {prov} • {ms}"))
                    elif ev.type == "error":
                        self._ui_queue.put(("status", f"Error: {ev.error}"))
                        return
            except Exception as exc:
                self._ui_queue.put(("status", f"Error: {exc}"))
            finally:
                if speak:
                    await sentence_queue.put(None)

        if speak:
            task = asyncio.create_task(consume())
            await self._tts.speak_stream(sentence_iter())
            if not task.done():
                await task
        else:
            await consume()

    def _poll_ui_queue(self) -> None:
        while True:
            try:
                kind, payload = self._ui_queue.get_nowait()
            except queue.Empty:
                break

            if kind == "toggle":
                if self._visible:
                    self.hide()
                else:
                    self._show_now()
            elif kind == "show":
                self._show_now()
            elif kind == "status":
                self.status_lbl.configure(text=str(payload))
            elif kind == "prepare":
                self._prepare_output(str(payload))
            elif kind == "append":
                self._append_output(str(payload))
            elif kind == "show_approval":
                self._show_now()
                self.root.geometry("680x350")
                self.approval_lbl.configure(text=str(payload))
                self.approval_frame.pack(fill="x", padx=12, pady=(0, 8))

        self.root.after(35, self._poll_ui_queue)

    def _show_now(self) -> None:
        self._visible = True
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()
        self.entry.focus_set()

    def run(self) -> None:
        """Start the Tkinter event loop on the main thread."""
        self.root.mainloop()
