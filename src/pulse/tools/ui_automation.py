"""Windows UI Automation (UIA) and hotkey control for desktop applications."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from pulse.security.policy import ActionTier, PolicyDecision, PolicyEngine
from pulse.tools.registry import ToolRegistry, ToolSpec


def _inspect_ui_sync(window_title: str, max_items: int) -> str:
    import uiautomation as auto

    with auto.UIAutomationInitializerInThread():
        root = auto.GetForegroundControl()
        if window_title.strip():
            target_win = auto.WindowControl(searchDepth=1, SubName=window_title.strip())
            if target_win.Exists(1, 0.2):
                root = target_win

        if root is None:
            return "No active Windows UI window found."

        win_name = getattr(root, "Name", "") or "Active Window"
        items: list[str] = []
        queue: list[tuple[Any, int]] = [(root, 0)]
        visited = 0

        while queue and len(items) < max_items and visited < 350:
            ctrl, depth = queue.pop(0)
            visited += 1
            ctype = str(getattr(ctrl, "ControlTypeName", "") or "")
            cname = str(getattr(ctrl, "Name", "") or "").strip()
            aid = str(getattr(ctrl, "AutomationId", "") or "").strip()

            if cname and depth > 0 and ctype in {
                "ButtonControl",
                "EditControl",
                "DocumentControl",
                "ListItemControl",
                "MenuItemControl",
                "TabItemControl",
                "CheckBoxControl",
                "ComboBoxControl",
                "HyperlinkControl",
                "TextControl",
            }:
                short_type = ctype.replace("Control", "")
                id_part = f" id={aid}" if aid else ""
                items.append(f"[{len(items) + 1}] {short_type}: \"{cname[:80]}\"{id_part}")

            if depth < 5:
                try:
                    for child in ctrl.GetChildren():
                        queue.append((child, depth + 1))
                except Exception:
                    continue

        if not items:
            return f"Window '{win_name}' has no accessible UIA controls (may require screen_ocr)."
        return f"Window: {win_name}\n" + "\n".join(items)


def _find_control(root: Any, control_name: str, control_type: str) -> Any | None:
    import uiautomation as auto

    target_low = control_name.strip().lower()
    type_low = control_type.strip().lower()
    queue: list[tuple[Any, int]] = [(root, 0)]
    visited = 0

    while queue and visited < 400:
        ctrl, depth = queue.pop(0)
        visited += 1
        cname = str(getattr(ctrl, "Name", "") or "").strip()
        ctype = str(getattr(ctrl, "ControlTypeName", "") or "").lower()
        aid = str(getattr(ctrl, "AutomationId", "") or "").strip()

        if (
            depth > 0
            and (target_low in cname.lower() or (aid and target_low == aid.lower()))
            and (not type_low or type_low in ctype)
        ):
            return ctrl

        if depth < 6:
            try:
                for child in ctrl.GetChildren():
                    queue.append((child, depth + 1))
            except Exception:
                continue

    _ = auto
    return None


def _click_ui_sync(control_name: str, window_title: str, control_type: str) -> str:
    import uiautomation as auto

    with auto.UIAutomationInitializerInThread():
        root = auto.GetForegroundControl()
        if window_title.strip():
            win = auto.WindowControl(searchDepth=1, SubName=window_title.strip())
            if win.Exists(1, 0.2):
                win.SetFocus()
                root = win

        if root is None:
            raise RuntimeError("Target window not found.")

        ctrl = _find_control(root, control_name, control_type)
        if ctrl is None:
            raise RuntimeError(f"UI control '{control_name}' not found. Run ui_inspect first.")

        try:
            invoke = ctrl.GetInvokePattern()
            if invoke is not None:
                invoke.Invoke()
                return f"Invoked '{getattr(ctrl, 'Name', control_name)}'."
        except Exception:
            pass

        ctrl.Click(simulateMove=False)
        return f"Clicked '{getattr(ctrl, 'Name', control_name)}'."


def _send_unicode_keys(text: str, press_enter: bool) -> None:
    """Type exact text directly via Windows SendInput (KEYEVENTF_UNICODE) with zero clipboard."""
    import ctypes
    import time
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)

    input_keyboard = 1
    keyeventf_keyup = 0x0002
    keyeventf_unicode = 0x0004
    vk_return = 0x0D

    class KeybdInput(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class MouseInput(ctypes.Structure):
        _fields_ = [
            ("dx", wintypes.LONG),
            ("dy", wintypes.LONG),
            ("mouseData", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class HardwareInput(ctypes.Structure):
        _fields_ = [
            ("uMsg", wintypes.DWORD),
            ("wParamL", wintypes.WORD),
            ("wParamH", wintypes.WORD),
        ]

    class InputUnion(ctypes.Union):
        _fields_ = [
            ("ki", KeybdInput),
            ("mi", MouseInput),
            ("hi", HardwareInput),
        ]

    class Input(ctypes.Structure):
        _fields_ = [
            ("type", wintypes.DWORD),
            ("union", InputUnion),
        ]

    user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(Input), ctypes.c_int)
    user32.SendInput.restype = wintypes.UINT

    def send_single(ev: Input) -> None:
        arr = (Input * 1)(ev)
        sent = user32.SendInput(1, arr, ctypes.sizeof(Input))
        if sent != 1:
            time.sleep(0.015)
            user32.SendInput(1, arr, ctypes.sizeof(Input))

    def send_vk(vk: int) -> None:
        down = Input(type=input_keyboard, union=InputUnion(ki=KeybdInput(vk, 0, 0, 0, 0)))
        up = Input(
            type=input_keyboard,
            union=InputUnion(ki=KeybdInput(vk, 0, keyeventf_keyup, 0, 0)),
        )
        send_single(down)
        time.sleep(0.008)
        send_single(up)

    # Normalize newlines and type character-by-character with WinUI3-safe pacing.
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    for ch in normalized:
        if ch == "\n":
            send_vk(vk_return)
            time.sleep(0.03)
            continue
        encoded = ch.encode("utf-16-le")
        for i in range(0, len(encoded), 2):
            code_unit = int.from_bytes(encoded[i : i + 2], "little")
            down = Input(
                type=input_keyboard,
                union=InputUnion(ki=KeybdInput(0, code_unit, keyeventf_unicode, 0, 0)),
            )
            up = Input(
                type=input_keyboard,
                union=InputUnion(
                    ki=KeybdInput(0, code_unit, keyeventf_unicode | keyeventf_keyup, 0, 0)
                ),
            )
            send_single(down)
            time.sleep(0.005)
            send_single(up)
        time.sleep(0.015)

    if press_enter:
        send_vk(vk_return)


def _type_ui_sync(
    control_name: str, text: str, window_title: str, press_enter: bool
) -> str:
    import time

    import uiautomation as auto

    with auto.UIAutomationInitializerInThread():
        root = auto.GetForegroundControl()
        if window_title.strip():
            win = auto.WindowControl(searchDepth=1, SubName=window_title.strip())
            if win.Exists(2, 0.2):
                win.SetFocus()
                time.sleep(0.55)
                root = win

        if root is None:
            raise RuntimeError("Target window not found.")

        if control_name.strip():
            ctrl = _find_control(root, control_name, "")
            if ctrl is None:
                raise RuntimeError(f"Input control '{control_name}' not found.")
            ctrl.Click(simulateMove=False)
            time.sleep(0.2)
            _send_unicode_keys(text, press_enter)
            return f"Typed into '{getattr(ctrl, 'Name', control_name)}'."

        time.sleep(0.55)
        _send_unicode_keys(text, press_enter)
        return "Typed into focused window."


def _hotkey_sync(keys: list[str]) -> str:
    import pyautogui

    cleaned = [k.strip().lower() for k in keys if k.strip()]
    if not cleaned:
        raise ValueError("No keys supplied.")
    pyautogui.hotkey(*cleaned)
    return f"Pressed hotkey: {' + '.join(cleaned)}"


def format_uia_snapshot(window_name: str, controls: list[tuple[str, str]]) -> str:
    """Format UIA control pairs cleanly (shared helper for tests and inspection)."""
    if not controls:
        return f"Window '{window_name}' has no accessible UIA controls."
    lines = [f"[{idx}] {ctype}: \"{cname}\"" for idx, (ctype, cname) in enumerate(controls, 1)]
    return f"Window: {window_name}\n" + "\n".join(lines)


def register_ui_tools(registry: ToolRegistry, policy: PolicyEngine) -> None:
    """Register ui_inspect, ui_click, ui_type, and ui_hotkey tools."""

    async def handle_inspect(args: dict[str, Any]) -> str:
        wtitle = str(args.get("window_title", ""))
        max_items = max(5, min(int(args.get("max_items", 40)), 80))
        return await asyncio.to_thread(_inspect_ui_sync, wtitle, max_items)

    async def handle_click(args: dict[str, Any]) -> str:
        return await asyncio.to_thread(
            _click_ui_sync,
            str(args["control_name"]),
            str(args.get("window_title", "")),
            str(args.get("control_type", "")),
        )

    async def handle_type(args: dict[str, Any]) -> str:
        return await asyncio.to_thread(
            _type_ui_sync,
            str(args.get("control_name", "")),
            str(args["text"]),
            str(args.get("window_title", "")),
            bool(args.get("press_enter", False)),
        )

    async def handle_hotkey(args: dict[str, Any]) -> str:
        raw = args["keys"]
        if isinstance(raw, str):
            keys = [k.strip() for k in json.loads(raw)] if raw.startswith("[") else raw.split("+")
        else:
            keys = [str(k) for k in raw]
        return await asyncio.to_thread(_hotkey_sync, keys)

    def read_cls(_args: dict[str, Any]) -> PolicyDecision:
        return PolicyDecision(
            tier=ActionTier.TIER_0_READ,
            allowed=True,
            requires_approval=False,
            reason="read-only UI accessibility inspection",
        )

    def mutate_cls(_args: dict[str, Any]) -> PolicyDecision:
        return PolicyDecision(
            tier=ActionTier.TIER_2_SYSTEM_MUTATE,
            allowed=True,
            requires_approval=policy.config.confirm_all_system_actions,
            reason="desktop UI interaction requires confirmation",
        )

    registry.register(
        ToolSpec(
            name="ui_inspect",
            description="Inspect buttons, inputs, tabs, and menus in the active/named Windows app.",
            parameters={
                "type": "object",
                "properties": {
                    "window_title": {
                        "type": "string",
                        "description": "Optional partial window title (blank = active window).",
                    },
                    "max_items": {"type": "integer", "description": "Max controls (default 40)."},
                },
            },
            handler=handle_inspect,
            classifier=read_cls,
        )
    )
    registry.register(
        ToolSpec(
            name="ui_click",
            description="Click a button, menu item, or control inside a desktop Windows app.",
            parameters={
                "type": "object",
                "properties": {
                    "control_name": {
                        "type": "string",
                        "description": "Visible control label or ID.",
                    },
                    "window_title": {"type": "string", "description": "Optional window title."},
                    "control_type": {
                        "type": "string",
                        "description": "Optional Button/Edit/MenuItem.",
                    },
                },
                "required": ["control_name"],
            },
            handler=handle_click,
            classifier=mutate_cls,
        )
    )
    registry.register(
        ToolSpec(
            name="ui_type",
            description="Type text into a desktop app control (optionally pressing Enter).",
            parameters={
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "Text to type."},
                    "control_name": {
                        "type": "string",
                        "description": "Optional target Edit control (blank = focused control).",
                    },
                    "window_title": {"type": "string", "description": "Optional window title."},
                    "press_enter": {"type": "boolean", "description": "Press Enter after typing."},
                },
                "required": ["text"],
            },
            handler=handle_type,
            classifier=mutate_cls,
        )
    )
    registry.register(
        ToolSpec(
            name="ui_hotkey",
            description="Press a keyboard shortcut such as ['ctrl', 'l'] or ['alt', 'tab'].",
            parameters={
                "type": "object",
                "properties": {
                    "keys": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "List of keys to press simultaneously.",
                    }
                },
                "required": ["keys"],
            },
            handler=handle_hotkey,
            classifier=mutate_cls,
        )
    )
