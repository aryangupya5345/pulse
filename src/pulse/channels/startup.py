"""Windows HKCU Run registry helper for zero-UAC Pulse startup on login."""

from __future__ import annotations

import sys
from pathlib import Path

from pulse.config import find_project_root

_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_VALUE_NAME = "PulseDesktop"


def build_startup_command(root: Path | None = None) -> str:
    """Build pythonw.exe startup command without spawning a visible terminal."""
    _ = root or find_project_root()
    py_exe = Path(sys.executable)
    pythonw = py_exe.with_name("pythonw.exe")
    exe = pythonw if pythonw.exists() else py_exe
    return f'"{exe}" -m pulse.channels.tray_entry'


def install_windows_startup(root: Path | None = None) -> str:
    """Register PulseDesktop in HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run."""
    import winreg

    cmd = build_startup_command(root)
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, _VALUE_NAME, 0, winreg.REG_SZ, cmd)
    return cmd


def uninstall_windows_startup() -> bool:
    """Remove PulseDesktop from HKCU Run registry key."""
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, _VALUE_NAME)
        return True
    except FileNotFoundError:
        return False
