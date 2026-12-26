"""Everyday Windows window, tab, scrolling, zoom, and quick-action automation."""

from __future__ import annotations

import asyncio
import ctypes
import time
from ctypes import wintypes
from datetime import datetime
from pathlib import Path
from typing import Any

from pulse.security.policy import ActionTier, PolicyDecision, PolicyEngine
from pulse.tools.registry import ToolRegistry, ToolSpec

_WINDOW_ACTIONS = (
    "list_windows",
    "minimize",
    "maximize",
    "restore",
    "focus",
    "close",
    "minimize_all",
    "snap_left",
    "snap_right",
    "new_tab",
    "close_tab",
    "reopen_tab",
    "next_tab",
    "prev_tab",
    "refresh",
    "go_back",
    "go_forward",
    "address_bar",
    "find_on_page",
    "scroll_down",
    "scroll_up",
    "page_down",
    "page_up",
    "scroll_top",
    "scroll_bottom",
    "zoom_in",
    "zoom_out",
    "zoom_reset",
    "press_escape",
    "press_enter",
    "undo",
    "redo",
    "select_all",
    "save",
    "switch_app",
    "task_view",
    "screenshot_save",
)

_SW_RESTORE = 9
_SW_MINIMIZE = 6
_SW_MAXIMIZE = 3
_WM_CLOSE = 0x0010
_KEYEVENTF_KEYUP = 0x0002
_MOUSEEVENTF_WHEEL = 0x0800

_VK_CTRL = 0x11
_VK_ALT = 0x12
_VK_SHIFT = 0x10
_VK_LWIN = 0x5B
_VK_TAB = 0x09
_VK_RETURN = 0x0D
_VK_ESCAPE = 0x1B
_VK_PRIOR = 0x21
_VK_NEXT = 0x22
_VK_END = 0x23
_VK_HOME = 0x24
_VK_LEFT = 0x25
_VK_RIGHT = 0x27
_VK_F5 = 0x74
_VK_PLUS = 0xBB
_VK_MINUS = 0xBD
_VK_0 = 0x30


def classify_window_action(action: str) -> PolicyDecision:
    """Classify everyday window/navigation actions as instant safe actions."""
    act = action.strip().lower()
    if act not in _WINDOW_ACTIONS:
        return PolicyDecision(
            tier=ActionTier.TIER_3_BLOCKED,
            allowed=False,
            requires_approval=False,
            reason=f"Unknown window_action '{act}'.",
        )
    if act == "list_windows":
        return PolicyDecision(
            tier=ActionTier.TIER_0_READ,
            allowed=True,
            requires_approval=False,
            reason="read-only window list",
        )
    return PolicyDecision(
        tier=ActionTier.TIER_1_WORKSPACE_WRITE,
        allowed=True,
        requires_approval=False,
        reason=f"everyday PC action '{act}'",
    )


def _send_combo(keys: list[int]) -> None:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    for vk in keys:
        user32.keybd_event(vk, 0, 0, 0)
        time.sleep(0.02)
    for vk in reversed(keys):
        user32.keybd_event(vk, 0, _KEYEVENTF_KEYUP, 0)
        time.sleep(0.015)


def _enum_visible_windows() -> list[tuple[int, str]]:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    windows: list[tuple[int, str]] = []
    enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def callback(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if title and title not in {"Program Manager", "Windows Input Experience"}:
            windows.append((int(hwnd), title))
        return True

    user32.EnumWindows(enum_proc_type(callback), 0)
    return windows


def _find_target_hwnd(target_title: str) -> tuple[int, str]:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    cleaned = target_title.strip().lower()
    if not cleaned:
        hwnd = int(user32.GetForegroundWindow())
        if not hwnd:
            raise RuntimeError("No active foreground window found.")
        length = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(max(1, length + 1))
        user32.GetWindowTextW(hwnd, buf, max(1, length + 1))
        return hwnd, buf.value.strip() or "Active window"

    wins = _enum_visible_windows()
    exact = [(h, t) for h, t in wins if t.lower() == cleaned]
    if exact:
        return exact[0]
    partial = [(h, t) for h, t in wins if cleaned in t.lower()]
    if partial:
        partial.sort(key=lambda item: len(item[1]))
        return partial[0]
    raise RuntimeError(f"No open window matching '{target_title}'.")


def _focus_hwnd(hwnd: int) -> None:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, _SW_RESTORE)
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.15)


def _scroll_mouse(direction: int, amount: int) -> str:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    notches = max(1, min(amount, 12))
    delta = 120 * direction
    for _ in range(notches):
        user32.mouse_event(_MOUSEEVENTF_WHEEL, 0, 0, delta, 0)
        time.sleep(0.03)
    return f"Scrolled {'down' if direction < 0 else 'up'}."


def _save_screenshot_sync() -> str:
    import mss
    import mss.tools

    out_dir = Path.home() / "Pictures" / "PulseScreenshots"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = out_dir / f"pulse_{stamp}.png"
    with mss.mss() as sct:
        shot = sct.grab(sct.monitors[1])
        mss.tools.to_png(shot.rgb, shot.size, output=str(out_path))
    return f"Saved screenshot to {out_path}."


def _execute_window_action_sync(action: str, window_title: str, amount: int) -> str:
    user32 = ctypes.WinDLL("user32", use_last_error=True)

    if action == "list_windows":
        wins = _enum_visible_windows()
        if not wins:
            return "No visible windows found."
        return "Open windows:\n" + "\n".join(f"- {t}" for _, t in wins[:25])

    if action == "minimize_all":
        _send_combo([_VK_LWIN, ord("D")])
        return "Toggled desktop view."

    if action in {"minimize", "maximize", "restore", "focus", "close", "snap_left", "snap_right"}:
        hwnd, title = _find_target_hwnd(window_title)
        if action == "minimize":
            user32.ShowWindow(hwnd, _SW_MINIMIZE)
            return f"Minimized {title}."
        if action == "maximize":
            user32.ShowWindow(hwnd, _SW_MAXIMIZE)
            return f"Maximized {title}."
        if action == "restore":
            user32.ShowWindow(hwnd, _SW_RESTORE)
            return f"Restored {title}."
        if action == "focus":
            _focus_hwnd(hwnd)
            return f"Switched to {title}."
        if action == "close":
            user32.PostMessageW(hwnd, _WM_CLOSE, 0, 0)
            return f"Closed {title}."
        _focus_hwnd(hwnd)
        _send_combo([_VK_LWIN, _VK_LEFT if action == "snap_left" else _VK_RIGHT])
        return f"Snapped {title} {'left' if action == 'snap_left' else 'right'}."

    if action == "screenshot_save":
        return _save_screenshot_sync()

    if action == "scroll_down":
        return _scroll_mouse(-1, amount)
    if action == "scroll_up":
        return _scroll_mouse(1, amount)

    combos: dict[str, tuple[list[int], str]] = {
        "new_tab": ([_VK_CTRL, ord("T")], "Opened new tab."),
        "close_tab": ([_VK_CTRL, ord("W")], "Closed tab."),
        "reopen_tab": ([_VK_CTRL, _VK_SHIFT, ord("T")], "Reopened closed tab."),
        "next_tab": ([_VK_CTRL, _VK_TAB], "Switched to next tab."),
        "prev_tab": ([_VK_CTRL, _VK_SHIFT, _VK_TAB], "Switched to previous tab."),
        "refresh": ([_VK_F5], "Refreshed page."),
        "go_back": ([_VK_ALT, _VK_LEFT], "Went back."),
        "go_forward": ([_VK_ALT, _VK_RIGHT], "Went forward."),
        "address_bar": ([_VK_CTRL, ord("L")], "Focused address bar."),
        "find_on_page": ([_VK_CTRL, ord("F")], "Opened find bar."),
        "page_down": ([_VK_NEXT], "Scrolled down one page."),
        "page_up": ([_VK_PRIOR], "Scrolled up one page."),
        "scroll_top": ([_VK_HOME], "Scrolled to top."),
        "scroll_bottom": ([_VK_END], "Scrolled to bottom."),
        "zoom_in": ([_VK_CTRL, _VK_PLUS], "Zoomed in."),
        "zoom_out": ([_VK_CTRL, _VK_MINUS], "Zoomed out."),
        "zoom_reset": ([_VK_CTRL, _VK_0], "Reset zoom."),
        "press_escape": ([_VK_ESCAPE], "Pressed Escape."),
        "press_enter": ([_VK_RETURN], "Pressed Enter."),
        "undo": ([_VK_CTRL, ord("Z")], "Undid last action."),
        "redo": ([_VK_CTRL, ord("Y")], "Redid action."),
        "select_all": ([_VK_CTRL, ord("A")], "Selected all."),
        "save": ([_VK_CTRL, ord("S")], "Triggered Save."),
        "switch_app": ([_VK_ALT, _VK_TAB], "Switched app."),
        "task_view": ([_VK_LWIN, _VK_TAB], "Opened Task View."),
    }
    if action in combos:
        keys, reply = combos[action]
        _send_combo(keys)
        return reply
    raise ValueError(f"Unsupported window action: {action}")


def register_window_manager_tools(registry: ToolRegistry, _policy: PolicyEngine) -> None:
    """Register everyday window, browser tab, scroll, zoom, and quick PC control tools."""

    async def handle_window_action(args: dict[str, Any]) -> str:
        action = str(args["action"]).strip().lower()
        window_title = str(args.get("window_title", "")).strip()
        amount = int(args.get("amount", 4))
        return await asyncio.to_thread(_execute_window_action_sync, action, window_title, amount)

    def classifier(args: dict[str, Any]) -> PolicyDecision:
        return classify_window_action(str(args.get("action", "")))

    registry.register(
        ToolSpec(
            name="window_action",
            description=(
                "Everyday Windows PC & browser control: list_windows, minimize/maximize/restore/"
                "focus/close/snap_left/snap_right any app, minimize_all, browser tabs "
                "(new_tab, close_tab, reopen_tab, next_tab, prev_tab, refresh, go_back, "
                "go_forward, address_bar, find_on_page), scroll_down/scroll_up/page_down/"
                "page_up/scroll_top/scroll_bottom, zoom_in/zoom_out/zoom_reset, press_escape "
                "(closes photos/popups), press_enter, undo, redo, select_all, save, switch_app, "
                "task_view, screenshot_save."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": list(_WINDOW_ACTIONS),
                        "description": "PC or window action to perform.",
                    },
                    "window_title": {
                        "type": "string",
                        "description": "Optional app/window name (blank = currently focused).",
                    },
                    "amount": {
                        "type": "integer",
                        "description": "Scroll notches for scroll_down/scroll_up (default 4).",
                    },
                },
                "required": ["action"],
            },
            handler=handle_window_action,
            classifier=classifier,
        )
    )
