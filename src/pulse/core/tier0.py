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
    "close tab": "close_tab",
    "reopen tab": "reopen_tab",
    "next tab": "next_tab",
    "previous tab": "prev_tab",
    "prev tab": "prev_tab",
    "refresh": "refresh",
    "refresh page": "refresh",
    "reload": "refresh",
    "reload page": "refresh",
    "go back": "go_back",
    "go forward": "go_forward",
    "scroll down": "scroll_down",
    "scroll up": "scroll_up",
    "page down": "page_down",
    "page up": "page_up",
    "scroll to top": "scroll_top",
    "scroll to bottom": "scroll_bottom",
    "zoom in": "zoom_in",
    "zoom out": "zoom_out",
    "reset zoom": "zoom_reset",
    "minimize": "minimize",
    "maximize": "maximize",
    "show desktop": "minimize_all",
    "minimize all": "minimize_all",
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

            return _execute_window_action_sync(command.split(":", 1)[1], "", 4)
        return f"Unknown Tier 0 command: {command}"
