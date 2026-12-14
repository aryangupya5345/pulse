"""Tier 0 deterministic instant local commands (<20 ms, zero LLM cost)."""

from __future__ import annotations

import re
from datetime import datetime

import psutil

_TIME_RE = re.compile(
    r"^(?:(?:what(?:'s| is)\s+the\s+|current\s+|local\s+)?time"
    r"|what\s+time\s+is\s+it)(?:\s+now)?\??$",
    re.IGNORECASE,
)
_DATE_RE = re.compile(
    r"^(?:(?:what(?:'s| is)\s+(?:the\s+)?)?(?:today(?:'s)?\s+)?date(?:\s+today)?"
    r"|what\s+date\s+is\s+it)\??$",
    re.IGNORECASE,
)
_STATS_RE = re.compile(
    r"^(?:check |show |get )?(?:pc |system |sys )?"
    r"(?:stats|status|health|ram|memory|cpu|battery|disk)"
    r"(?:\s+usage|\s+space|\s+status)?\??$",
    re.IGNORECASE,
)
_UNLOAD_RE = re.compile(
    r"^(?:/?unload(?:\s+models?)?|free\s+(?:local\s+)?ram)$",
    re.IGNORECASE,
)
_HELP_RE = re.compile(r"^(?:/?help|commands|\?)$", re.IGNORECASE)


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
    """Matches and executes ultra-fast local commands without calling any LLM."""

    def match(self, text: str) -> str | None:
        """Return an instant command identifier if text maps cleanly to Tier 0."""
        cleaned = text.strip()
        if not cleaned:
            return None
        if _TIME_RE.fullmatch(cleaned):
            return "time"
        if _DATE_RE.fullmatch(cleaned):
            return "date"
        if _STATS_RE.fullmatch(cleaned):
            return "system_stats"
        if _UNLOAD_RE.fullmatch(cleaned):
            return "unload_local"
        if _HELP_RE.fullmatch(cleaned):
            return "help"
        return None

    def execute_sync(self, command: str) -> str:
        """Execute synchronous Tier 0 commands (time, date, system_stats, help)."""
        now = datetime.now().astimezone()
        if command == "time":
            return f"Local time: {now.strftime('%I:%M:%S %p (%Z)')}"
        if command == "date":
            return f"Today's date: {now.strftime('%A, %B %d, %Y')}"
        if command == "system_stats":
            return format_system_stats()
        if command == "help":
            return (
                "Pulse v0.1.0 Instant Commands & Modes:\n"
                "- Instant (<20ms): time, date, system stats / ram / cpu / battery / disk, "
                "unload, help\n"
                "- Force private local Ollama for one message: prefix with #local\n"
                "- REPL commands: /auto, /local, /cloud, /providers, "
                "/status, /unload, /clear, /exit"
            )
        return f"Unknown Tier 0 command: {command}"
