"""Instant video & web-series playback control (skip ads/intro, seek +/-10s, fullscreen, etc.)."""

from __future__ import annotations

import asyncio
import ctypes
import time
from typing import Any

import httpx

from pulse.config import ProvidersConfig
from pulse.security.policy import ActionTier, PolicyDecision, PolicyEngine
from pulse.security.vault import SecretVault
from pulse.tools.registry import ToolRegistry, ToolSpec
from pulse.tools.vision import locate_and_click_visual

_MEDIA_ACTIONS = (
    "play_pause",
    "forward_10",
    "backward_10",
    "forward_seconds",
    "backward_seconds",
    "fullscreen",
    "exit_fullscreen",
    "mute_video",
    "captions_toggle",
    "next_episode",
    "speed_up",
    "speed_down",
    "skip_ad",
    "skip_intro",
)

_VK_SPACE = 0x20
_VK_ESCAPE = 0x1B
_VK_LEFT = 0x25
_VK_RIGHT = 0x27
_VK_SHIFT = 0x10
_VK_M = 0x4D
_VK_F = 0x46
_VK_C = 0x43
_VK_N = 0x4E
_VK_OEM_PERIOD = 0xBE
_VK_OEM_COMMA = 0xBC


def classify_media_control(action: str) -> PolicyDecision:
    """Classify media/video controls: all safe playback actions run immediately."""
    act = action.strip().lower()
    if act not in _MEDIA_ACTIONS:
        return PolicyDecision(
            tier=ActionTier.TIER_3_BLOCKED,
            allowed=False,
            requires_approval=False,
            reason=f"Unknown media_control action '{act}'.",
        )
    return PolicyDecision(
        tier=ActionTier.TIER_1_WORKSPACE_WRITE,
        allowed=True,
        requires_approval=False,
        reason=f"instant video control '{act}'",
    )


def _tap_vk(vk: int, *, shift: bool = False) -> None:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    if shift:
        user32.keybd_event(_VK_SHIFT, 0, 0, 0)
        time.sleep(0.02)
    user32.keybd_event(vk, 0, 0, 0)
    time.sleep(0.03)
    user32.keybd_event(vk, 0, 0x0002, 0)
    if shift:
        time.sleep(0.02)
        user32.keybd_event(_VK_SHIFT, 0, 0x0002, 0)


def _exec_video_key_sync(action: str, seconds: int | None) -> str:
    if action == "play_pause":
        _tap_vk(_VK_SPACE)
        return "Toggled play/pause."
    if action == "forward_10":
        _tap_vk(_VK_RIGHT)
        time.sleep(0.06)
        _tap_vk(_VK_RIGHT)
        return "Skipped forward 10 seconds."
    if action == "backward_10":
        _tap_vk(_VK_LEFT)
        time.sleep(0.06)
        _tap_vk(_VK_LEFT)
        return "Rewound 10 seconds."
    if action in ("forward_seconds", "backward_seconds"):
        secs = max(5, min(int(seconds if seconds is not None else 10), 300))
        taps = max(1, round(secs / 5))
        vk = _VK_RIGHT if action == "forward_seconds" else _VK_LEFT
        for _ in range(taps):
            _tap_vk(vk)
            time.sleep(0.05)
        direction = "forward" if vk == _VK_RIGHT else "backward"
        return f"Seeked {direction} ~{taps * 5} seconds."
    if action == "fullscreen":
        _tap_vk(_VK_F)
        return "Toggled fullscreen."
    if action == "exit_fullscreen":
        _tap_vk(_VK_ESCAPE)
        return "Exited fullscreen."
    if action == "mute_video":
        _tap_vk(_VK_M)
        return "Toggled video mute."
    if action == "captions_toggle":
        _tap_vk(_VK_C)
        return "Toggled captions/subtitles."
    if action == "next_episode":
        _tap_vk(_VK_N, shift=True)
        return "Triggered next episode/video."
    if action == "speed_up":
        _tap_vk(_VK_OEM_PERIOD, shift=True)
        return "Increased playback speed."
    if action == "speed_down":
        _tap_vk(_VK_OEM_COMMA, shift=True)
        return "Decreased playback speed."
    raise ValueError(f"Unsupported video key action: {action}")


def register_media_control_tools(
    registry: ToolRegistry,
    http_client: httpx.AsyncClient,
    vault: SecretVault,
    providers_cfg: ProvidersConfig,
    policy: PolicyEngine,
) -> None:
    """Register video/web-series media_control tool including vision-powered skip_ad."""

    async def handle_media_control(args: dict[str, Any]) -> str:
        action = str(args["action"]).strip().lower()
        raw_sec = args.get("seconds")
        seconds = int(raw_sec) if raw_sec is not None else None

        if action in ("skip_ad", "skip_intro"):
            target = (
                "Skip Ad or Skip Ads button in the video player"
                if action == "skip_ad"
                else "Skip Intro, Skip Recap, or Next Episode button in the video player"
            )
            ok, msg = await locate_and_click_visual(
                http_client, vault, providers_cfg, policy, target
            )
            return msg if ok else f"No visible {action.replace('_', ' ')} button right now."

        return await asyncio.to_thread(_exec_video_key_sync, action, seconds)

    def classifier(args: dict[str, Any]) -> PolicyDecision:
        return classify_media_control(str(args.get("action", "")))

    registry.register(
        ToolSpec(
            name="media_control",
            description=(
                "Control YouTube, Netflix, Prime Video, Hotstar, VLC, and browser videos: "
                "play_pause, forward_10, backward_10, forward_seconds/backward_seconds, "
                "fullscreen, exit_fullscreen, mute_video, captions_toggle, next_episode, "
                "speed_up, speed_down, skip_ad, skip_intro."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": list(_MEDIA_ACTIONS),
                        "description": "Video playback action.",
                    },
                    "seconds": {
                        "type": "integer",
                        "description": "Optional seconds for forward_seconds/backward_seconds.",
                    },
                },
                "required": ["action"],
            },
            handler=handle_media_control,
            classifier=classifier,
        )
    )
