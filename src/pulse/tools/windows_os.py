"""Native Windows OS tools: Start Menu discovery, app launch, clipboard, and sys stats."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import psutil

from pulse.core.tier0 import format_system_stats
from pulse.security.policy import ActionTier, PolicyDecision, PolicyEngine
from pulse.tools.registry import ToolRegistry, ToolSpec

_COMMON_APPS: dict[str, str] = {
    "notepad": "notepad.exe",
    "calculator": "calc.exe",
    "calc": "calc.exe",
    "paint": "mspaint.exe",
    "explorer": "explorer.exe",
    "file explorer": "explorer.exe",
    "task manager": "taskmgr.exe",
    "cmd": "cmd.exe",
    "powershell": "powershell.exe",
    "terminal": "wt.exe",
    "windows terminal": "wt.exe",
    "settings": "ms-settings:",
    "vscode": "code",
    "vs code": "code",
}

_FILLER_WORDS = frozenset({"browser", "app", "application", "desktop", "the"})
_BROWSER_ALIASES: dict[str, str] = {
    "edge": "msedge",
    "microsoft edge": "msedge",
    "google chrome": "chrome",
}


def _normalize_app_query(name: str) -> str:
    tokens = [t for t in name.strip().lower().split() if t not in _FILLER_WORDS]
    return " ".join(tokens) if tokens else name.strip().lower()


_APP_CACHE_TTL_S = 60.0
_reg_cache: tuple[float, dict[str, Path]] | None = None
_start_menu_cache: tuple[float, dict[str, Path]] | None = None


def discover_registry_app_paths(*, refresh: bool = False) -> dict[str, Path]:
    """Dynamically discover installed executables via Windows App Paths registry (60s TTL)."""
    global _reg_cache
    now = time.monotonic()
    if not refresh and _reg_cache is not None and _reg_cache[0] > now:
        return dict(_reg_cache[1])

    import winreg

    found: dict[str, Path] = {}
    subkey = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, subkey) as root_key:
                idx = 0
                while True:
                    try:
                        child_name = winreg.EnumKey(root_key, idx)
                        idx += 1
                    except OSError:
                        break
                    try:
                        with winreg.OpenKey(root_key, child_name) as app_key:
                            exe_raw, _ = winreg.QueryValueEx(app_key, "")
                        cleaned = str(exe_raw).strip().strip('"')
                        exe_path = Path(cleaned)
                        if exe_path.is_file():
                            found.setdefault(Path(child_name).stem.lower(), exe_path)
                    except OSError:
                        continue
        except OSError:
            continue
    _reg_cache = (now + _APP_CACHE_TTL_S, found)
    return dict(found)


def discover_app_executable(name: str) -> Path | None:
    """Dynamically resolve an installed Windows executable from Registry App Paths or PATH."""
    norm = _normalize_app_query(name)
    alias = _BROWSER_ALIASES.get(name.strip().lower(), _BROWSER_ALIASES.get(norm, norm))
    reg_apps = discover_registry_app_paths()

    for key in (name.strip().lower(), norm, alias):
        if key in reg_apps:
            return reg_apps[key]

    for key, path in reg_apps.items():
        if alias and alias in key:
            return path

    for candidate in (alias, norm, f"{alias}.exe"):
        found = shutil.which(candidate)
        if found:
            return Path(found)
    return None


def discover_start_menu_apps(*, refresh: bool = False) -> dict[str, Path]:
    """Scan Windows Start Menu directories for .lnk shortcuts (60s TTL cache)."""
    global _start_menu_cache
    now = time.monotonic()
    if not refresh and _start_menu_cache is not None and _start_menu_cache[0] > now:
        return dict(_start_menu_cache[1])

    roots = [
        Path(os.environ.get("APPDATA", ""))
        / "Microsoft"
        / "Windows"
        / "Start Menu"
        / "Programs",
        Path(os.environ.get("PROGRAMDATA", ""))
        / "Microsoft"
        / "Windows"
        / "Start Menu"
        / "Programs",
    ]
    apps: dict[str, Path] = {}
    for root in roots:
        if not root.exists():
            continue
        for lnk in root.rglob("*.lnk"):
            key = lnk.stem.lower()
            apps.setdefault(key, lnk)
    _start_menu_cache = (now + _APP_CACHE_TTL_S, apps)
    return dict(apps)


def _clipboard_read_sync() -> str:
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", "Get-Clipboard -Raw"],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    return proc.stdout or "(clipboard empty)"


def _clipboard_write_sync(text: str) -> None:
    subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "$input | Set-Clipboard",
        ],
        input=text,
        text=True,
        capture_output=True,
        timeout=5,
        check=True,
    )


def _has_uri_protocol(scheme: str) -> bool:
    """Dynamically check if a Windows app URI scheme (e.g. 'whatsapp:') is registered."""
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, scheme.rstrip(":")):
            return True
    except OSError:
        return False


def can_resolve_local_app(target: str) -> bool:
    """Fast cached check whether target maps to a known/installed local Windows app."""
    low = target.strip().lower()
    if not low or low.endswith((".ps1", ".bat", ".cmd", ".vbs", ".msi")):
        return False
    if low in _COMMON_APPS:
        return True
    if discover_app_executable(low) is not None:
        return True
    norm = _normalize_app_query(low)
    apps = discover_start_menu_apps()
    if low in apps or norm in apps:
        return True
    return bool(low.isalpha() and len(low) >= 4 and _has_uri_protocol(low))


def launch_url_in_browser_sync(url: str, browser: str) -> str:
    """Open URL directly in any dynamically discovered browser (~15ms, no Playwright)."""
    exe = discover_app_executable(browser)
    if exe is None:
        raise FileNotFoundError(f"Browser '{browser}' not found on this PC.")
    subprocess.Popen([str(exe), url], shell=False)
    return f"Opened {url} in {browser.strip().title()}."


def _launch_app_sync(target: str) -> str:
    cleaned = target.strip()
    low = cleaned.lower()

    if low.startswith(("https://", "http://", "ms-settings:", "whatsapp:")):
        os.startfile(cleaned)
        return f"Opened URI: {cleaned}"

    if low in _COMMON_APPS:
        mapped = _COMMON_APPS[low]
        if mapped.startswith("ms-"):
            os.startfile(mapped)
            return f"Opened Windows setting: {mapped}"
        found = shutil.which(mapped)
        if found:
            subprocess.Popen([found], shell=False)
            return f"Launched {cleaned} ({found})"

    reg_exe = discover_app_executable(cleaned)
    if reg_exe is not None:
        subprocess.Popen([str(reg_exe)], shell=False)
        return f"Launched {cleaned} ({reg_exe.name})"

    apps = discover_start_menu_apps()
    norm = _normalize_app_query(cleaned)
    for key in (low, norm):
        if key in apps:
            os.startfile(str(apps[key]))
            return f"Launched Start Menu shortcut: {apps[key].name}"

    fuzzy = [(name, p) for name, p in apps.items() if norm in name or low in name]
    if fuzzy:
        fuzzy.sort(key=lambda item: len(item[0]))
        best_name, best_path = fuzzy[0]
        os.startfile(str(best_path))
        return f"Launched matched app '{best_name}' ({best_path.name})"

    exe = shutil.which(cleaned)
    if exe:
        subprocess.Popen([exe], shell=False)
        return f"Launched executable: {exe}"

    if norm.isalpha() and len(norm) >= 4 and _has_uri_protocol(norm):
        os.startfile(f"{norm}:")
        return f"Opened {cleaned} ({norm}:)"

    raise FileNotFoundError(
        f"Could not find installed app matching '{cleaned}'. Try app_list first."
    )


def register_windows_tools(registry: ToolRegistry, policy: PolicyEngine) -> None:
    """Register sys_info, app_list, app_open, clipboard_read, clipboard_write."""

    async def handle_sys_info(_args: dict[str, Any]) -> str:
        base = format_system_stats()
        procs: list[tuple[float, str]] = []
        for p in psutil.process_iter(["name", "memory_info"]):
            try:
                mem_mb = p.info["memory_info"].rss / (1024 * 1024)
                procs.append((mem_mb, str(p.info["name"])))
            except Exception:
                continue
        top = sorted(procs, reverse=True)[:5]
        top_lines = "\n".join(f"  - {name}: {mb:.0f} MB" for mb, name in top)
        return f"{base}\nTop RAM processes:\n{top_lines}"

    async def handle_app_list(args: dict[str, Any]) -> str:
        flt = str(args.get("filter_text", "")).strip().lower()
        apps = await asyncio.to_thread(discover_start_menu_apps)
        names = sorted({*apps.keys(), *_COMMON_APPS.keys()})
        if flt:
            names = [n for n in names if flt in n]
        if not names:
            return f"No installed apps matching '{flt}'."
        return "Installed / known apps:\n" + "\n".join(f"- {n}" for n in names[:60])

    async def handle_app_open(args: dict[str, Any]) -> str:
        target = str(args["target"]).strip()
        if target.lower().startswith(("http://", "https://")):
            err = policy.validate_external_url(target)
            if err is not None:
                raise ValueError(err)
        return await asyncio.to_thread(_launch_app_sync, target)

    async def handle_clip_read(_args: dict[str, Any]) -> str:
        return await asyncio.to_thread(_clipboard_read_sync)

    async def handle_clip_write(args: dict[str, Any]) -> str:
        text = str(args["text"])
        await asyncio.to_thread(_clipboard_write_sync, text)
        return f"Copied {len(text)} characters to Windows clipboard."

    def read_tier(_args: dict[str, Any]) -> PolicyDecision:
        return PolicyDecision(
            tier=ActionTier.TIER_0_READ,
            allowed=True,
            requires_approval=False,
            reason="read-only OS inspection",
        )

    def workspace_tier(_args: dict[str, Any]) -> PolicyDecision:
        return policy.classify_system_action("desktop system action")

    def app_open_cls(args: dict[str, Any]) -> PolicyDecision:
        target = str(args.get("target", "")).strip()
        low = target.lower()
        if low.endswith((".ps1", ".bat", ".cmd", ".vbs", ".msi")):
            return PolicyDecision(
                tier=ActionTier.TIER_2_SYSTEM_MUTATE,
                allowed=True,
                requires_approval=True,
                reason="launching script/installer requires confirmation",
            )
        return workspace_tier(args)

    registry.register(
        ToolSpec(
            name="sys_info",
            description="Get live CPU, RAM, disk, battery, and top memory processes.",
            parameters={"type": "object", "properties": {}},
            handler=handle_sys_info,
            classifier=read_tier,
        )
    )
    registry.register(
        ToolSpec(
            name="app_list",
            description="List installed Windows Start Menu and common applications.",
            parameters={
                "type": "object",
                "properties": {
                    "filter_text": {"type": "string", "description": "Optional substring filter."},
                },
            },
            handler=handle_app_list,
            classifier=read_tier,
        )
    )
    registry.register(
        ToolSpec(
            name="app_open",
            description=(
                "Launch a Windows app by name (Chrome, Notepad, VS Code, WhatsApp) "
                "or open an https URL."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "App name or URL to open."},
                },
                "required": ["target"],
            },
            handler=handle_app_open,
            classifier=app_open_cls,
        )
    )
    registry.register(
        ToolSpec(
            name="clipboard_read",
            description="Read the current text from the Windows clipboard.",
            parameters={"type": "object", "properties": {}},
            handler=handle_clip_read,
            classifier=read_tier,
        )
    )
    registry.register(
        ToolSpec(
            name="clipboard_write",
            description="Copy text onto the Windows clipboard.",
            parameters={
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "Text to copy."},
                },
                "required": ["text"],
            },
            handler=handle_clip_write,
            classifier=workspace_tier,
        )
    )
