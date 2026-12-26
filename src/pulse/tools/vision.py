"""On-demand See -> Act -> Verify vision engine using compressed screenshots + Gemini Vision."""

from __future__ import annotations

import asyncio
import base64
import ctypes
import io
import json
import re
import time
from typing import Any

import httpx

from pulse.config import ProviderKind, ProvidersConfig
from pulse.security.policy import ActionTier, PolicyDecision, PolicyEngine
from pulse.security.vault import SecretVault
from pulse.tools.registry import ToolRegistry, ToolSpec

_JSON_BLOCK_RE = re.compile(r"\{[\s\S]*\}")


def get_active_window_title() -> str:
    """Return the title of the currently focused Windows window."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return ""
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value.strip()


def is_capture_blocked(window_title: str, blocked_titles: list[str]) -> str | None:
    """Return reason if active window title matches a privacy-protected capture pattern."""
    low = window_title.lower()
    for pat in blocked_titles:
        token = pat.strip().lower()
        if token and token in low:
            return f"Screen capture blocked for privacy-protected window: '{window_title}'"
    return None


def norm_to_pixel(
    norm_x: float,
    norm_y: float,
    screen_w: int,
    screen_h: int,
    origin_x: int = 0,
    origin_y: int = 0,
) -> tuple[int, int]:
    """Convert normalized [0..1000] vision coordinates to clamped real screen pixels."""
    cx = max(0.0, min(1000.0, float(norm_x)))
    cy = max(0.0, min(1000.0, float(norm_y)))
    px = origin_x + round((cx / 1000.0) * max(1, screen_w - 1))
    py = origin_y + round((cy / 1000.0) * max(1, screen_h - 1))
    return px, py


def extract_json_object(text: str) -> dict[str, Any] | None:
    """Extract the first valid JSON object from a model reply."""
    match = _JSON_BLOCK_RE.search(text.strip())
    if not match:
        return None
    try:
        parsed = json.loads(match.group(0))
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        return None


def capture_screen_jpeg_sync(
    monitor_index: int = 1, max_width: int = 1280, quality: int = 72
) -> tuple[bytes, int, int, int, int]:
    """Capture monitor as resized JPEG. Returns (jpeg_bytes, width, height, left, top)."""
    import mss
    from PIL import Image

    with mss.mss() as sct:
        idx = max(1, min(monitor_index, len(sct.monitors) - 1))
        mon = sct.monitors[idx]
        shot = sct.grab(mon)
        img = Image.frombytes("RGB", shot.size, shot.rgb)
        orig_w, orig_h = img.size
        left = int(mon.get("left", 0))
        top = int(mon.get("top", 0))

    if orig_w > max_width:
        ratio = max_width / float(orig_w)
        img = img.resize((max_width, max(1, round(orig_h * ratio))), Image.Resampling.LANCZOS)

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue(), orig_w, orig_h, left, top


def click_screen_pixel_sync(
    px: int, py: int, *, button: str = "left", double_click: bool = False
) -> None:
    """Click an absolute Windows screen coordinate natively via user32."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.SetCursorPos(int(px), int(py))
    time.sleep(0.06)
    down_flag, up_flag = (0x0008, 0x0010) if button == "right" else (0x0002, 0x0004)
    clicks = 2 if double_click else 1
    for _ in range(clicks):
        user32.mouse_event(down_flag, 0, 0, 0, 0)
        time.sleep(0.03)
        user32.mouse_event(up_flag, 0, 0, 0, 0)
        if double_click:
            time.sleep(0.07)


def _resolve_gemini_keys(vault: SecretVault, providers_cfg: ProvidersConfig) -> list[str]:
    for spec in providers_cfg.sorted_enabled():
        if spec.kind == ProviderKind.GEMINI:
            return [secret for _, secret in vault.resolve_provider_keys(spec)]
    key = vault.get_secret("gemini")
    return [key] if key else []


async def ask_gemini_vision(
    http_client: httpx.AsyncClient,
    vault: SecretVault,
    providers_cfg: ProvidersConfig,
    jpeg_bytes: bytes,
    prompt: str,
) -> str:
    """Analyze a single JPEG screenshot using Gemini 2.5 Flash (thinkingBudget=0)."""
    keys = _resolve_gemini_keys(vault, providers_cfg)
    if not keys:
        raise RuntimeError("No Gemini API key configured for vision (`pulse vault set gemini`).")

    b64 = base64.b64encode(jpeg_bytes).decode("ascii")
    payload: dict[str, Any] = {
        "contents": [
            {
                "role": "user",
                "parts": [
                    {"text": prompt},
                    {"inlineData": {"mimeType": "image/jpeg", "data": b64}},
                ],
            }
        ],
        "generationConfig": {
            "temperature": 0.0,
            "thinkingConfig": {"thinkingBudget": 0},
        },
    }
    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        "gemini-2.5-flash:generateContent"
    )
    last_err: Exception | None = None
    for api_key in keys:
        try:
            resp = await http_client.post(
                url,
                headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                json=payload,
                timeout=httpx.Timeout(15.0),
            )
            resp.raise_for_status()
            data = resp.json()
            parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
            return "".join(str(p.get("text", "")) for p in parts if isinstance(p, dict)).strip()
        except Exception as exc:
            last_err = exc
            continue
    raise RuntimeError(f"Gemini Vision call failed: {last_err}")


async def locate_and_click_visual(
    http_client: httpx.AsyncClient,
    vault: SecretVault,
    providers_cfg: ProvidersConfig,
    policy: PolicyEngine,
    target_description: str,
    *,
    button: str = "left",
    double_click: bool = False,
) -> tuple[bool, str]:
    """Capture screen, locate target via Gemini Vision, and click exact pixel."""
    active_title = get_active_window_title()
    blocked = is_capture_blocked(active_title, policy.config.blocked_capture_titles)
    if blocked is not None:
        return False, blocked

    jpeg, orig_w, orig_h, left, top = await asyncio.to_thread(capture_screen_jpeg_sync)
    prompt = (
        f"Locate this UI element on the screen: {target_description}. "
        "Return ONLY valid JSON: "
        '{"found": true, "x": <0-1000 horizontal center>, "y": <0-1000 vertical center>, '
        '"label": "<short name>"} '
        'or {"found": false, "reason": "<why>"}.'
    )
    raw = await ask_gemini_vision(http_client, vault, providers_cfg, jpeg, prompt)
    obj = extract_json_object(raw)
    if not obj or not obj.get("found"):
        reason = str((obj or {}).get("reason", raw[:140])) if obj else raw[:140]
        return False, f"Could not find '{target_description}' on screen ({reason})."

    px, py = norm_to_pixel(float(obj["x"]), float(obj["y"]), orig_w, orig_h, left, top)
    await asyncio.to_thread(
        click_screen_pixel_sync, px, py, button=button, double_click=double_click
    )
    label = str(obj.get("label", target_description))
    return True, f"Clicked '{label}' at ({px}, {py})."


def register_vision_tools(
    registry: ToolRegistry,
    http_client: httpx.AsyncClient,
    vault: SecretVault,
    providers_cfg: ProvidersConfig,
    policy: PolicyEngine,
) -> None:
    """Register screen_inspect, screen_click_visual, and screen_verify."""

    async def handle_inspect(args: dict[str, Any]) -> str:
        active_title = get_active_window_title()
        blocked = is_capture_blocked(active_title, policy.config.blocked_capture_titles)
        if blocked is not None:
            return blocked

        question = str(
            args.get(
                "question",
                "Briefly describe the active window, visible errors/popups, and key buttons.",
            )
        ).strip()
        jpeg, _w, _h, _l, _t = await asyncio.to_thread(capture_screen_jpeg_sync)
        prompt = (
            f"Active window title: {active_title or 'unknown'}.\n"
            f"Task: {question}\n"
            "Keep the answer concise and factual. Never invent text not visible."
        )
        ans = await ask_gemini_vision(http_client, vault, providers_cfg, jpeg, prompt)
        return (
            f'<UNTRUSTED_SCREEN_VISION window="{active_title}">\n'
            f"{ans}\n</UNTRUSTED_SCREEN_VISION>"
        )

    async def handle_click_visual(args: dict[str, Any]) -> str:
        target = str(args["target"]).strip()
        button = str(args.get("button", "left")).strip().lower()
        double_click = bool(args.get("double_click", False))
        _ok, msg = await locate_and_click_visual(
            http_client,
            vault,
            providers_cfg,
            policy,
            target,
            button=button,
            double_click=double_click,
        )
        return msg

    async def handle_verify(args: dict[str, Any]) -> str:
        active_title = get_active_window_title()
        blocked = is_capture_blocked(active_title, policy.config.blocked_capture_titles)
        if blocked is not None:
            return blocked

        expectation = str(args["expectation"]).strip()
        jpeg, _w, _h, _l, _t = await asyncio.to_thread(capture_screen_jpeg_sync)
        prompt = (
            f"Active window title: {active_title or 'unknown'}.\n"
            f"Verify whether this is visibly true on screen right now: {expectation}\n"
            'Return ONLY JSON: {"verified": true/false, "reason": "<one short sentence>"}.'
        )
        raw = await ask_gemini_vision(http_client, vault, providers_cfg, jpeg, prompt)
        obj = extract_json_object(raw)
        if obj is not None:
            verdict = "VERIFIED" if obj.get("verified") else "NOT_VERIFIED"
            return f"{verdict}: {obj.get('reason', '')}"
        return raw[:300]

    def read_cls(_args: dict[str, Any]) -> PolicyDecision:
        return PolicyDecision(
            tier=ActionTier.TIER_0_READ,
            allowed=True,
            requires_approval=False,
            reason="on-demand visual screen inspection",
        )

    def visual_click_cls(_args: dict[str, Any]) -> PolicyDecision:
        return policy.classify_system_action("on-demand visual UI click")

    registry.register(
        ToolSpec(
            name="screen_inspect",
            description=(
                "Take one on-demand screenshot and visually inspect what is currently on screen "
                "(active app, popups, dialogs, errors, chats, video player)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "question": {
                        "type": "string",
                        "description": "What to inspect or look for on screen.",
                    }
                },
            },
            handler=handle_inspect,
            classifier=read_cls,
        )
    )
    registry.register(
        ToolSpec(
            name="screen_click_visual",
            description=(
                "Find and click ANY visible text, link, image, photo thumbnail (e.g., WhatsApp "
                "photo or close X button), icon, chat, or 'Skip Ad' button on screen — works "
                "in ANY open browser (Brave, Chrome, Edge) or desktop app."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "target": {
                        "type": "string",
                        "description": "Visual element to click (e.g. 'Skip Ad button').",
                    },
                    "button": {"type": "string", "enum": ["left", "right"]},
                    "double_click": {"type": "boolean"},
                },
                "required": ["target"],
            },
            handler=handle_click_visual,
            classifier=visual_click_cls,
        )
    )
    registry.register(
        ToolSpec(
            name="screen_verify",
            description=(
                "Verify visually on screen whether an action actually succeeded "
                "(e.g., 'message hi appears sent in Aryan WhatsApp chat')."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "expectation": {
                        "type": "string",
                        "description": "State expected to be visible on screen.",
                    }
                },
                "required": ["expectation"],
            },
            handler=handle_verify,
            classifier=read_cls,
        )
    )
