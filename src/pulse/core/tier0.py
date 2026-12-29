"""Tier 0 deterministic instant local commands (<30 ms, zero LLM cost)."""

from __future__ import annotations

import re
from datetime import datetime

import psutil

from pulse import __version__

_PREFIX_RE = re.compile(r"^(?:(?:hey|ok|okay)\s+pulse[,:\s]+|please\s+)", re.IGNORECASE)
_TRAIL_RE = re.compile(r"[\s.!?,]+$")

_TIME_RE = re.compile(
    r"^(?:(?:what(?:'s| is)\s+the\s+|current\s+|local\s+)?time"
    r"|what\s+time\s+is\s+it)(?:\s+now)?$",
    re.IGNORECASE,
)
_DATE_RE = re.compile(
    r"^(?:(?:what(?:'s| is)\s+(?:the\s+)?)?(?:today(?:'s)?\s+)?date(?:\s+today)?"
    r"|what\s+date\s+is\s+it)$",
    re.IGNORECASE,
)
_STATS_RE = re.compile(
    r"^(?:check |show |get )?(?:pc |system |sys )?"
    r"(?:stats|status|health|ram|memory|cpu|battery|disk)"
    r"(?:\s+usage|\s+space|\s+status)?$",
    re.IGNORECASE,
)
_UNLOAD_RE = re.compile(
    r"^(?:/?unload(?:\s+models?)?|free\s+(?:local\s+)?ram)$",
    re.IGNORECASE,
)
_HELP_RE = re.compile(r"^(?:/?help|commands|\?)$", re.IGNORECASE)

_VOL_SET_RE = re.compile(
    r"^(?:set\s+)?volume(?:\s+(?:to|at))?\s+(\d{1,3})\s*%?$", re.IGNORECASE
)
_BRI_SET_RE = re.compile(
    r"^(?:set\s+)?brightness(?:\s+(?:to|at))?\s+(\d{1,3})\s*%?$", re.IGNORECASE
)
_COMPOUND_GUARD_RE = re.compile(
    r"\b(?:and|then|after|search|play|type|write|click|fill|login|sign\s+in|send|message|"
    r"msg|find|watch|check|read|save|delete|install|explain|how|why|what)\b",
    re.IGNORECASE,
)
_WIN_VERB_RE = re.compile(
    r"^(minimize|maximize|restore|focus|switch\s+to)(?:\s+(?:the\s+|this\s+|current\s+|active\s+)?"
    r"([a-z0-9 .+\-]{2,32}))?$",
    re.IGNORECASE,
)
_SNAP_RE = re.compile(
    r"^snap(?:\s+(?:this|the|current|active))?(?:\s+window)?\s+(left|right)$",
    re.IGNORECASE,
)
_CLOSE_WIN_RE = re.compile(
    r"^close(?:\s+(?:this|the|active|current))?\s+window$",
    re.IGNORECASE,
)
_OPEN_SITE_IN_BROWSER_RE = re.compile(
    r"^(?:open|launch|go\s+to)\s+([a-z0-9.\- ]+?)\s+(?:in|on|using|with)\s+([a-z0-9 .\-]+)$",
    re.IGNORECASE,
)
_OPEN_APP_RE = re.compile(
    r"^(?:open|launch|start)\s+(?:the\s+)?([a-z0-9 .+\-]{2,36})$",
    re.IGNORECASE,
)
_SEARCH_NEW_TAB_RE = re.compile(
    r"^search(?:\s+for)?\s+(.+?)\s+(?:in\s+(?:a\s+|an\s+)?(?:new|another)\s+tab|new\s+tab)$",
    re.IGNORECASE,
)
_SEARCH_IN_CHAT_RE = re.compile(
    r"^(?:search(?:\s+for)?\s+(.+?)\s+(?:in|inside)\s+(?:this\s+|the\s+)?chat"
    r"|search\s+(?:in|inside)\s+(?:this\s+|the\s+)?chat\s+(?:for\s+)?(.+?))$",
    re.IGNORECASE,
)
_SEARCH_AUTO_RE = re.compile(
    r"^search(?:\s+for)?\s+(.+)$",
    re.IGNORECASE,
)
_TYPE_RAW_RE = re.compile(
    r"^(?:(?:hey|ok|okay)\s+pulse[,:\s]+|please\s+)?type\s+(.+?)"
    r"(\s+and\s+(?:press|hit)?\s*enter)?\s*$",
    re.IGNORECASE,
)
_SEARCH_COMPOUND_RE = re.compile(
    r"\b(?:and\s+(?:play|open|click|watch|send|type))\b", re.IGNORECASE
)
_DOMAIN_RE = re.compile(r"^[a-z0-9][a-z0-9\-]*(?:\.[a-z0-9\-]+)+$", re.IGNORECASE)
_GENERIC_WINDOW_WORDS = frozenset({"", "this", "window", "app", "screen", "it", "this window"})
_KNOWN_SITES: dict[str, str] = {
    "youtube": "https://www.youtube.com",
    "yt": "https://www.youtube.com",
    "google": "https://www.google.com",
    "gmail": "https://mail.google.com",
    "github": "https://github.com",
    "chatgpt": "https://chatgpt.com",
    "netflix": "https://www.netflix.com",
    "prime": "https://www.primevideo.com",
    "prime video": "https://www.primevideo.com",
    "hotstar": "https://www.hotstar.com",
    "jiohotstar": "https://www.hotstar.com",
    "spotify": "https://open.spotify.com",
    "instagram": "https://www.instagram.com",
    "twitter": "https://x.com",
    "x": "https://x.com",
    "reddit": "https://www.reddit.com",
    "linkedin": "https://www.linkedin.com",
    "facebook": "https://www.facebook.com",
    "whatsapp web": "https://web.whatsapp.com",
    "wikipedia": "https://www.wikipedia.org",
    "amazon": "https://www.amazon.in",
    "flipkart": "https://www.flipkart.com",
}

_DIRECT_SYS: dict[str, str] = {
    "mute": "volume_mute",
    "mute sound": "volume_mute",
    "mute audio": "volume_mute",
    "unmute": "volume_unmute",
    "unmute sound": "volume_unmute",
    "volume up": "volume_up",
    "increase volume": "volume_up",
    "turn up volume": "volume_up",
    "volume down": "volume_down",
    "decrease volume": "volume_down",
    "turn down volume": "volume_down",
    "brightness up": "brightness_up",
    "increase brightness": "brightness_up",
    "brightness down": "brightness_down",
    "decrease brightness": "brightness_down",
    "dark mode": "theme_dark",
    "switch to dark mode": "theme_dark",
    "enable dark mode": "theme_dark",
    "light mode": "theme_light",
    "switch to light mode": "theme_light",
    "enable light mode": "theme_light",
    "lock screen": "lock",
    "lock pc": "lock",
    "lock laptop": "lock",
}

_DIRECT_MEDIA: dict[str, str] = {
    "pause": "play_pause",
    "resume": "play_pause",
    "play pause": "play_pause",
    "pause video": "play_pause",
    "resume video": "play_pause",
    "forward 10 seconds": "forward_10",
    "skip forward 10 seconds": "forward_10",
    "go forward 10 seconds": "forward_10",
    "10 seconds forward": "forward_10",
    "forward 10": "forward_10",
    "backward 10 seconds": "backward_10",
    "go back 10 seconds": "backward_10",
    "rewind 10 seconds": "backward_10",
    "10 seconds back": "backward_10",
    "backward 10": "backward_10",
    "fullscreen": "fullscreen",
    "full screen": "fullscreen",
    "exit fullscreen": "exit_fullscreen",
    "exit full screen": "exit_fullscreen",
    "mute video": "mute_video",
    "captions": "captions_toggle",
    "toggle captions": "captions_toggle",
    "toggle subtitles": "captions_toggle",
    "next episode": "next_episode",
    "speed up": "speed_up",
    "slow down": "speed_down",
}

_DIRECT_WINDOW: dict[str, str] = {
    "new tab": "new_tab",
    "open new tab": "new_tab",
    "open a new tab": "new_tab",
    "close tab": "close_tab",
    "close this tab": "close_tab",
    "reopen tab": "reopen_tab",
    "next tab": "next_tab",
    "previous tab": "prev_tab",
    "prev tab": "prev_tab",
    "refresh": "refresh",
    "refresh page": "refresh",
    "reload": "refresh",
    "reload page": "refresh",
    "go back": "go_back",
    "go back a page": "go_back",
    "go forward": "go_forward",
    "scroll down": "scroll_down",
    "scroll down a bit": "scroll_down",
    "scroll up": "scroll_up",
    "scroll up a bit": "scroll_up",
    "page down": "page_down",
    "page up": "page_up",
    "scroll to top": "scroll_top",
    "scroll to bottom": "scroll_bottom",
    "zoom in": "zoom_in",
    "zoom out": "zoom_out",
    "reset zoom": "zoom_reset",
    "minimize": "minimize",
    "maximize": "maximize",
    "restore": "restore",
    "show desktop": "minimize_all",
    "show my desktop": "minimize_all",
    "minimize all": "minimize_all",
    "minimize everything": "minimize_all",
    "hide all windows": "minimize_all",
    "close photo": "press_escape",
    "press escape": "press_escape",
    "undo": "undo",
    "redo": "redo",
    "select all": "select_all",
    "switch app": "switch_app",
    "take a screenshot": "screenshot_save",
    "save screenshot": "screenshot_save",
}


def format_system_stats() -> str:
    """Collect live CPU, RAM, disk, and battery metrics via psutil."""
    vm = psutil.virtual_memory()
    cpu_pct = psutil.cpu_percent(interval=0.05)
    disk = psutil.disk_usage("C:\\")
    battery = psutil.sensors_battery()

    used_gb = (vm.total - vm.available) / (1024**3)
    total_gb = vm.total / (1024**3)
    avail_gb = vm.available / (1024**3)
    disk_free_gb = disk.free / (1024**3)
    disk_total_gb = disk.total / (1024**3)

    lines = [
        f"CPU: {cpu_pct:.1f}%",
        f"RAM: {used_gb:.2f} / {total_gb:.2f} GB used ({avail_gb:.2f} GB free, {vm.percent:.0f}%)",
        f"Disk (C:): {disk_free_gb:.1f} GB free / {disk_total_gb:.1f} GB",
    ]
    if battery is not None:
        plugged = "AC plugged" if battery.power_plugged else "on battery"
        lines.append(f"Battery: {battery.percent:.0f}% ({plugged})")
    return "\n".join(lines)


class Tier0Executor:
    """Matches and executes ultra-fast single-intent local commands without calling any LLM."""

    def _normalize(self, text: str) -> str:
        s = _TRAIL_RE.sub("", text.strip())
        # Strip optional leading wake/polite prefix once.
        s = _PREFIX_RE.sub("", s).strip()
        s = _PREFIX_RE.sub("", s).strip()
        return _TRAIL_RE.sub("", s).lower()

    def match(self, text: str) -> str | None:
        """Return an instant command identifier if text maps cleanly to Tier 0."""
        cleaned = text.strip()
        if not cleaned:
            return None
        norm = self._normalize(cleaned)
        if not norm:
            return None

        # Preserve exact case/characters for direct zero-clipboard typing (passwords/messages/etc.).
        type_m = _TYPE_RAW_RE.match(_TRAIL_RE.sub("", cleaned))
        if type_m and not type_m.group(1).strip().lower().startswith(("in ", "into ")):
            # Leave multi-clause "type hello and click send" to the LLM agent.
            raw_text = type_m.group(1).strip()
            if raw_text and " and click " not in raw_text.lower():
                press_enter = "1" if type_m.group(2) else "0"
                return f"ctx_type:{press_enter}:{raw_text}"

        if _TIME_RE.fullmatch(norm):
            return "time"
        if _DATE_RE.fullmatch(norm):
            return "date"
        if _STATS_RE.fullmatch(norm):
            return "system_stats"
        if _UNLOAD_RE.fullmatch(norm):
            return "unload_local"
        if _HELP_RE.fullmatch(norm):
            return "help"

        vol_m = _VOL_SET_RE.fullmatch(norm)
        if vol_m:
            return f"sys:volume_set:{vol_m.group(1)}"
        bri_m = _BRI_SET_RE.fullmatch(norm)
        if bri_m:
            return f"sys:brightness_set:{bri_m.group(1)}"
        if norm in _DIRECT_SYS:
            return f"sys:{_DIRECT_SYS[norm]}"
        if norm in _DIRECT_MEDIA:
            return f"media:{_DIRECT_MEDIA[norm]}"
        if norm in _DIRECT_WINDOW:
            return f"win:{_DIRECT_WINDOW[norm]}"

        # Universal context-aware search (preserves original query text).
        stripped_no_prefix = _PREFIX_RE.sub("", _TRAIL_RE.sub("", cleaned)).strip()
        if not _SEARCH_COMPOUND_RE.search(stripped_no_prefix):
            nt_m = _SEARCH_NEW_TAB_RE.fullmatch(stripped_no_prefix)
            if nt_m:
                return f"ctx_search:new_tab:{nt_m.group(1).strip()}"
            ic_m = _SEARCH_IN_CHAT_RE.fullmatch(stripped_no_prefix)
            if ic_m:
                q_chat = (ic_m.group(1) or ic_m.group(2) or "").strip()
                if q_chat:
                    return f"ctx_search:in_chat:{q_chat}"
            auto_m = _SEARCH_AUTO_RE.fullmatch(stripped_no_prefix)
            if auto_m:
                q_auto = auto_m.group(1).strip()
                if q_auto and not re.search(r"\b(?:the web|web|online|google)\b$", q_auto, re.I):
                    return f"ctx_search:auto:{q_auto}"

        if not _COMPOUND_GUARD_RE.search(norm):
            snap_m = _SNAP_RE.fullmatch(norm)
            if snap_m:
                return f"win:snap_{snap_m.group(1).lower()}"
            if _CLOSE_WIN_RE.fullmatch(norm):
                return "win:close"
            win_m = _WIN_VERB_RE.fullmatch(norm)
            if win_m:
                verb = win_m.group(1).lower()
                action = "focus" if verb.startswith("switch") else verb
                target = (win_m.group(2) or "").strip()
                if target in _GENERIC_WINDOW_WORDS:
                    return f"win:{action}" if action != "focus" else None
                return f"win:{action}:{target}"

            site_m = _OPEN_SITE_IN_BROWSER_RE.fullmatch(norm)
            if site_m:
                raw_site = site_m.group(1).strip().lower()
                raw_browser = site_m.group(2).strip().lower()
                url = _KNOWN_SITES.get(raw_site)
                if url is None and _DOMAIN_RE.fullmatch(raw_site):
                    url = f"https://{raw_site}"
                if url is not None:
                    from pulse.tools.windows_os import discover_app_executable

                    if discover_app_executable(raw_browser) is not None:
                        return f"open_url:{raw_browser}:{url}"

            open_m = _OPEN_APP_RE.fullmatch(norm)
            if open_m:
                raw_target = open_m.group(1).strip().lower()
                if raw_target not in _KNOWN_SITES and not any(
                    tok in f" {raw_target} "
                    for tok in (" in ", " on ", " for ", " with ", " to ", " tab ")
                ):
                    from pulse.tools.windows_os import can_resolve_local_app

                    if can_resolve_local_app(raw_target):
                        return f"open_app:{raw_target}"
        return None

    def execute_sync(self, command: str) -> str:
        """Execute synchronous Tier 0 commands instantly without LLM latency."""
        now = datetime.now().astimezone()
        if command == "time":
            return f"Local time: {now.strftime('%I:%M:%S %p (%Z)')}"
        if command == "date":
            return f"Today's date: {now.strftime('%A, %B %d, %Y')}"
        if command == "system_stats":
            return format_system_stats()
        if command == "help":
            return (
                f"Pulse v{__version__} Instant Commands (<30ms, zero API cost):\n"
                "- System: time, date, status/ram/cpu/battery/disk, mute/unmute, "
                "volume <0-100>/up/down, brightness <0-100>/up/down, dark/light mode, lock\n"
                "- Media: pause/resume, forward/backward 10 seconds, fullscreen, captions, "
                "next episode\n"
                "- Windows/Tabs: new/close/next/prev tab, refresh, scroll up/down, zoom in/out, "
                "minimize/maximize, show desktop, close photo, take a screenshot\n"
                "- Private local Ollama: #local | REPL: /auto /local /cloud /unload /exit"
            )
        if command.startswith("sys:"):
            from pulse.tools.system_control import _execute_system_control_sync

            parts = command.split(":")
            action = parts[1]
            val = int(parts[2]) if len(parts) == 3 else None
            return _execute_system_control_sync(action, val)
        if command.startswith("media:"):
            from pulse.tools.media_control import _exec_video_key_sync

            return _exec_video_key_sync(command.split(":", 1)[1], None)
        if command.startswith("win:"):
            from pulse.tools.window_manager import _execute_window_action_sync

            parts = command.split(":", 2)
            action = parts[1]
            win_title = parts[2] if len(parts) == 3 else ""
            try:
                return _execute_window_action_sync(action, win_title, 4)
            except Exception as exc:
                return str(exc)
        if command.startswith("open_url:"):
            from pulse.tools.windows_os import launch_url_in_browser_sync

            _, browser, url = command.split(":", 2)
            try:
                return launch_url_in_browser_sync(url, browser)
            except Exception as exc:
                return str(exc)
        if command.startswith("ctx_search:"):
            from pulse.tools.context_actions import smart_search_sync

            _, scope, query = command.split(":", 2)
            try:
                return smart_search_sync(query, scope=scope)
            except Exception as exc:
                return str(exc)
        if command.startswith("ctx_type:"):
            from pulse.tools.context_actions import type_direct_sync

            _, enter_flag, raw_text = command.split(":", 2)
            try:
                return type_direct_sync(raw_text, press_enter=(enter_flag == "1"))
            except Exception as exc:
                return str(exc)
        if command.startswith("open_app:"):
            from pulse.tools.windows_os import _launch_app_sync

            target = command.split(":", 1)[1]
            try:
                return _launch_app_sync(target)
            except Exception as exc:
                return str(exc)
        return f"Unknown Tier 0 command: {command}"
