"""Windows System Tray icon + Global Hotkeys (`Alt+Space`, `Ctrl+Shift+Space`) for Pulse."""

from __future__ import annotations

import asyncio
import threading
from typing import Any

import httpx
import pystray
from PIL import Image, ImageDraw
from pynput import keyboard

from pulse.channels.overlay import PulseOverlayWindow
from pulse.config import load_providers, load_settings
from pulse.core.agent import PulseEngine


def _build_tray_icon_image() -> Image.Image:
    size = 64
    img = Image.new("RGBA", (size, size), (15, 23, 42, 0))
    draw = ImageDraw.Draw(img)
    draw.ellipse((4, 4, 60, 60), fill=(14, 165, 233, 255))
    draw.ellipse((18, 18, 46, 46), fill=(248, 250, 252, 255))
    return img


class PulseDesktopApp:
    """Runs background async engine, global hotkeys, pystray icon, and overlay bar."""

    def __init__(self) -> None:
        self.settings = load_settings()
        self.providers = load_providers()
        self.loop = asyncio.new_event_loop()
        self._client: httpx.AsyncClient | None = None
        self._engine: PulseEngine | None = None
        self._loop_ready = threading.Event()
        self._hotkeys: keyboard.GlobalHotKeys | None = None
        self._tray: Any = None
        self.overlay: PulseOverlayWindow | None = None

    def _start_async_loop(self) -> None:
        asyncio.set_event_loop(self.loop)
        self._client = httpx.AsyncClient(http2=True, follow_redirects=True)
        self._engine = PulseEngine(
            settings=self.settings,
            providers_cfg=self.providers,
            http_client=self._client,
        )
        self.loop.run_until_complete(self._engine.network.start())
        self._loop_ready.set()
        self.loop.run_forever()

    def _unload_ram(self) -> None:
        if self._engine is None:
            return
        asyncio.run_coroutine_threadsafe(self._engine.unload_local_models(), self.loop)

    def _exit_app(self) -> None:
        if self._hotkeys is not None:
            self._hotkeys.stop()
        if self._tray is not None:
            self._tray.stop()
        if self.overlay is not None:
            self.overlay.root.after(0, self.overlay.root.quit)

    def run(self) -> None:
        """Start background async runtime, global hotkeys, system tray, and overlay UI."""
        bg_thread = threading.Thread(target=self._start_async_loop, daemon=True)
        bg_thread.start()
        self._loop_ready.wait(timeout=5.0)
        assert self._engine is not None

        self.overlay = PulseOverlayWindow(self.loop, self._engine)
        cfg = self.settings.desktop
        self._hotkeys = keyboard.GlobalHotKeys(
            {
                cfg.overlay_hotkey: self.overlay.toggle,
                cfg.voice_hotkey: self.overlay.trigger_voice,
                cfg.stop_hotkey: self.overlay.stop_voice,
            }
        )
        self._hotkeys.start()

        overlay = self.overlay
        menu = pystray.Menu(
            pystray.MenuItem("Open Pulse Bar (Alt+Space)", overlay.toggle),
            pystray.MenuItem("Voice Listen (Ctrl+Shift+Space)", overlay.trigger_voice),
            pystray.MenuItem("Stop Speaking (Ctrl+Shift+X)", overlay.stop_voice),
            pystray.MenuItem("Unload Local Ollama RAM", self._unload_ram),
            pystray.MenuItem("Exit Pulse", self._exit_app),
        )
        self._tray = pystray.Icon("pulse", _build_tray_icon_image(), "Pulse AI", menu)
        tray_thread = threading.Thread(target=self._tray.run, daemon=True)
        tray_thread.start()

        try:
            self.overlay.run()
        finally:
            if self._engine is not None:
                asyncio.run_coroutine_threadsafe(self._engine.network.stop(), self.loop)
            if self._client is not None:
                asyncio.run_coroutine_threadsafe(self._client.aclose(), self.loop)
            self.loop.call_soon_threadsafe(self.loop.stop)
