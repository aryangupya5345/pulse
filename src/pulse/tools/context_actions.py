"""Universal context-aware foreground app detection, smart search, and zero-clipboard typing."""

from __future__ import annotations

import asyncio
import ctypes
import time
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote_plus

import psutil

from pulse.security.policy import ActionTier, PolicyDecision, PolicyEngine
from pulse.tools.registry import ToolRegistry, ToolSpec
from pulse.tools.ui_automation import _send_unicode_keys

_KEYEVENTF_KEYUP = 0x0002
_VK_CTRL = 0x11
_VK_SHIFT = 0x10
_VK_ALT = 0x12

_BROWSER_PROCS = frozenset(
    {
        "chrome.exe",
        "brave.exe",
        "msedge.exe",
        "firefox.exe",
        "opera.exe",
        "vivaldi.exe",
        "arc.exe",
        "zen.exe",
        "chromium.exe",
    }
)

_PASSWORD_TITLE_HINTS = (
    "password",
    "passcode",
    "pin",
    "app lock",
    "unlock",
    "enter lock",
    "sign in",
    "log in",
    "credential",
)


@dataclass(slots=True)
class ActiveAppContext:
    """Lightweight (<0.5 ms) snapshot of the currently focused Windows application."""

    hwnd: int
    title: str
    process_name: str
    app_kind: str

    def is_sensitive_input(self) -> bool:
        low = self.title.lower()
        return any(hint in low for hint in _PASSWORD_TITLE_HINTS)

    def summary(self) -> str:
        if not self.title and not self.process_name:
            return "Unknown active window"
        return f"{self.title} [{self.process_name} / {self.app_kind}]"


def classify_app_kind(title: str, process_name: str) -> str:
    """Classify any foreground window into a practical automation category."""
    t = title.lower()
    p = process_name.lower()

    # Specific web/desktop apps detected by title FIRST (works inside any browser or PWA!).
    if "youtube" in t:
        return "youtube"
    if "whatsapp" in p or "whatsapp" in t:
        return "whatsapp"
    if "telegram" in p or "telegram" in t:
        return "telegram"
    if "discord" in p or "discord" in t:
        return "discord"
    if "slack" in p or "slack" in t:
        return "slack"
    if "teams" in p or "microsoft teams" in t:
        return "teams"
    if "spotify" in p or "spotify" in t:
        return "spotify"
    if "netflix" in t:
        return "netflix"
    if "prime video" in t:
        return "prime"
    if "hotstar" in t:
        return "hotstar"
    if any(k in p for k in ("code.exe", "cursor.exe", "antigravity.exe", "windsurf.exe")):
        return "vscode"
    if any(k in t for k in ("visual studio code", "antigravity", "cursor")):
        return "vscode"
    if p == "explorer.exe":
        return "explorer"
    if "settings" in p or (p == "applicationframehost.exe" and "settings" in t):
        return "settings"
    if p in _BROWSER_PROCS:
        return "browser"
    return "other"


def get_foreground_context() -> ActiveAppContext:
    """Inspect the active foreground window without screenshots or UIA overhead (<0.5 ms)."""
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        hwnd = int(user32.GetForegroundWindow())
        if not hwnd:
            return ActiveAppContext(0, "", "", "other")
        length = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(max(1, length + 1))
        user32.GetWindowTextW(hwnd, buf, max(1, length + 1))
        title = buf.value.strip()

        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        proc_name = ""
        if pid.value:
            try:
                proc_name = psutil.Process(int(pid.value)).name()
            except Exception:
                proc_name = ""
        return ActiveAppContext(
            hwnd=hwnd,
            title=title,
            process_name=proc_name,
            app_kind=classify_app_kind(title, proc_name),
        )
    except Exception:
        return ActiveAppContext(0, "", "", "other")


def _send_vk_combo(keys: list[int]) -> None:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    for vk in keys:
        user32.keybd_event(vk, 0, 0, 0)
        time.sleep(0.015)
    for vk in reversed(keys):
        user32.keybd_event(vk, 0, _KEYEVENTF_KEYUP, 0)
        time.sleep(0.012)


def _clear_and_type(text: str, press_enter: bool) -> None:
    _send_vk_combo([_VK_CTRL, ord("A")])
    time.sleep(0.03)
    _send_unicode_keys(text, press_enter=press_enter)


def _open_web_search_in_browser(query: str, preferred_proc: str) -> str:
    """Open Google search URL in active/discovered Chromium browser cleanly."""
    from pulse.tools.windows_os import discover_app_executable, launch_url_in_browser_sync

    url = f"https://www.google.com/search?q={quote_plus(query)}"
    stem = preferred_proc.lower().removesuffix(".exe")
    if stem and discover_app_executable(stem) is not None:
        launch_url_in_browser_sync(url, stem)
        return f"Searched '{query}' in a new tab."
    for candidate in ("brave", "chrome", "msedge"):
        if discover_app_executable(candidate) is not None:
            launch_url_in_browser_sync(url, candidate)
            return f"Searched '{query}' in {candidate.title()}."
    import os

    os.startfile(url)
    return f"Searched '{query}' in default browser."


def smart_search_sync(query: str, scope: str = "auto") -> str:
    """Perform context-aware search inside the active app, active chat, or a new tab.

    scope:
      - 'auto': detect active app (YouTube, WhatsApp, VS Code, Explorer, browser, any app)
      - 'new_tab': open a new browser tab and search Google
      - 'in_chat': search messages inside the currently open chat/channel
      - 'web': search on the web in a browser tab
    """
    q = query.strip()
    if not q:
        raise ValueError("Search query cannot be empty.")
    ctx = get_foreground_context()
    sc = scope.strip().lower() or "auto"

    # 1. Explicit "in another tab" / "in a new tab".
    if sc == "new_tab" or sc == "web":
        if ctx.process_name.lower() in _BROWSER_PROCS:
            _send_vk_combo([_VK_CTRL, ord("T")])
            time.sleep(0.18)
            _send_unicode_keys(q, press_enter=True)
            return f"Searched '{q}' in a new tab."
        return _open_web_search_in_browser(q, ctx.process_name)

    # 2. Explicit "search <x> in chat" (works across WhatsApp, Telegram, Discord, Slack, Teams).
    if sc == "in_chat":
        if ctx.app_kind == "whatsapp":
            # WhatsApp Desktop: Ctrl+Shift+F searches messages inside the active chat.
            _send_vk_combo([_VK_CTRL, _VK_SHIFT, ord("F")])
            time.sleep(0.22)
            _clear_and_type(q, press_enter=True)
            return f"Searched '{q}' in WhatsApp chat."
        if ctx.app_kind in {"telegram", "discord", "slack", "teams"}:
            _send_vk_combo([_VK_CTRL, ord("F")])
            time.sleep(0.18)
            _clear_and_type(q, press_enter=True)
            return f"Searched '{q}' in {ctx.app_kind.title()} chat."
        _send_vk_combo([_VK_CTRL, ord("F")])
        time.sleep(0.15)
        _clear_and_type(q, press_enter=True)
        return f"Searched '{q}' in current app."

    # 3. Auto-detect active application and trigger its native search behavior.
    kind = ctx.app_kind
    if kind == "youtube":
        # Press Escape first in case a popup/menu has focus, then '/' for YouTube search bar.
        _send_vk_combo([0xBF])  # VK_OEM_2 ('/') focuses YouTube search bar
        time.sleep(0.14)
        _clear_and_type(q, press_enter=True)
        return f"Searched YouTube for '{q}'."

    if kind == "whatsapp":
        # WhatsApp Desktop: Ctrl+F focuses contact/chat search box.
        _send_vk_combo([_VK_CTRL, ord("F")])
        time.sleep(0.2)
        _clear_and_type(q, press_enter=False)
        return f"Searched WhatsApp for '{q}'."

    if kind == "spotify":
        _send_vk_combo([_VK_CTRL, ord("L")])
        time.sleep(0.18)
        _clear_and_type(q, press_enter=True)
        return f"Searched Spotify for '{q}'."

    if kind in {"slack", "discord", "teams"}:
        _send_vk_combo([_VK_CTRL, ord("K")])
        time.sleep(0.18)
        _clear_and_type(q, press_enter=False)
        return f"Searched {kind.title()} for '{q}'."

    if kind == "telegram":
        _send_vk_combo([_VK_CTRL, ord("F")])
        time.sleep(0.18)
        _clear_and_type(q, press_enter=False)
        return f"Searched Telegram for '{q}'."

    if kind in {"netflix", "prime", "hotstar"}:
        _send_vk_combo([0xBF])  # '/' quick search
        time.sleep(0.18)
        _clear_and_type(q, press_enter=True)
        return f"Searched {kind.title()} for '{q}'."

    if kind == "vscode":
        _send_vk_combo([_VK_CTRL, _VK_SHIFT, ord("F")])
        time.sleep(0.18)
        _clear_and_type(q, press_enter=True)
        return f"Searched workspace for '{q}'."

    if kind == "explorer":
        _send_vk_combo([_VK_CTRL, ord("E")])
        time.sleep(0.18)
        _clear_and_type(q, press_enter=True)
        return f"Searched File Explorer for '{q}'."

    if kind == "browser":
        _send_vk_combo([_VK_CTRL, ord("L")])
        time.sleep(0.14)
        _clear_and_type(q, press_enter=True)
        return f"Searched browser for '{q}'."

    # Universal fallback for EVERY other Windows application (Word, Notepad, PDF, etc.).
    _send_vk_combo([_VK_CTRL, ord("F")])
    time.sleep(0.15)
    _clear_and_type(q, press_enter=True)
    label = ctx.title[:30] if ctx.title else (ctx.process_name or "active app")
    return f"Searched {label} for '{q}'."


def type_direct_sync(text: str, press_enter: bool = False) -> str:
    """Type text directly into the active input/password field with zero clipboard usage."""
    if not text:
        raise ValueError("Text to type cannot be empty.")
    ctx = get_foreground_context()
    _send_unicode_keys(text, press_enter=press_enter)
    if ctx.is_sensitive_input():
        # Never echo passwords/PINs back to console, TTS, or logs.
        return f"Typed {len(text)} characters into protected field."
    return f"Typed {len(text)} characters."


def register_context_tools(registry: ToolRegistry, _policy: PolicyEngine) -> None:
    """Register active_window_context and smart_search tools."""

    async def handle_context(_args: dict[str, Any]) -> str:
        ctx = await asyncio.to_thread(get_foreground_context)
        return ctx.summary()

    async def handle_smart_search(args: dict[str, Any]) -> str:
        query = str(args["query"]).strip()
        scope = str(args.get("scope", "auto")).strip().lower()
        return await asyncio.to_thread(smart_search_sync, query, scope)

    def read_cls(_args: dict[str, Any]) -> PolicyDecision:
        return PolicyDecision(
            tier=ActionTier.TIER_0_READ,
            allowed=True,
            requires_approval=False,
            reason="read-only active window inspection",
        )

    def search_cls(_args: dict[str, Any]) -> PolicyDecision:
        return PolicyDecision(
            tier=ActionTier.TIER_1_WORKSPACE_WRITE,
            allowed=True,
            requires_approval=False,
            reason="context-aware in-app or tab search",
        )

    registry.register(
        ToolSpec(
            name="active_window_context",
            description="Get the currently focused Windows app title, process, and app kind.",
            parameters={"type": "object", "properties": {}},
            handler=handle_context,
            classifier=read_cls,
        )
    )
    registry.register(
        ToolSpec(
            name="smart_search",
            description=(
                "Context-aware search across ANY open app: searches inside YouTube, WhatsApp "
                "(people by default, or messages with scope='in_chat'), Telegram, Discord, Slack, "
                "Spotify, VS Code/Antigravity, File Explorer, browser address bar, or opens a "
                "new tab with scope='new_tab'. Uses zero-clipboard Unicode typing."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "What to search for."},
                    "scope": {
                        "type": "string",
                        "enum": ["auto", "new_tab", "in_chat", "web"],
                        "description": (
                            "auto = search inside currently open app; "
                            "new_tab = open another browser tab and search; "
                            "in_chat = search messages inside active chat."
                        ),
                    },
                },
                "required": ["query"],
            },
            handler=handle_smart_search,
            classifier=search_cls,
        )
    )
