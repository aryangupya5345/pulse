"""Tests for v1.4.0 window_action policy classification."""

from __future__ import annotations

from pulse.security.policy import ActionTier
from pulse.tools.window_manager import classify_window_action


def test_window_action_classifies_read_instant_and_invalid() -> None:
    d_list = classify_window_action("list_windows")
    assert d_list.tier == ActionTier.TIER_0_READ
    assert d_list.requires_approval is False

    for act in (
        "minimize",
        "maximize",
        "restore",
        "focus",
        "close",
        "snap_left",
        "snap_right",
        "minimize_all",
        "new_tab",
        "close_tab",
        "scroll_down",
        "scroll_up",
        "zoom_in",
        "press_escape",
        "screenshot_save",
    ):
        dec = classify_window_action(act)
        assert dec.allowed is True
        assert dec.requires_approval is False

    bad = classify_window_action("format_drive")
    assert bad.allowed is False
    assert bad.tier == ActionTier.TIER_3_BLOCKED
