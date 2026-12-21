"""Tests for native Windows system_control policy gating and value clamping."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from pulse.security.audit import AuditLogger
from pulse.security.policy import ActionTier, PermissionsConfig, PolicyEngine
from pulse.tools.registry import ToolRegistry
from pulse.tools.system_control import (
    clamp_percent,
    classify_system_control,
    register_system_control_tools,
)


def test_clamp_percent_bounds() -> None:
    assert clamp_percent(-20) == 0
    assert clamp_percent(0) == 0
    assert clamp_percent(55.6) == 56
    assert clamp_percent(140) == 100


def test_system_control_policy_separates_instant_vs_sensitive() -> None:
    for instant in (
        "volume_set",
        "volume_up",
        "volume_mute",
        "brightness_set",
        "brightness_down",
        "media_play_pause",
        "theme_dark",
        "theme_light",
        "lock",
        "cancel_shutdown",
    ):
        dec = classify_system_control(instant)
        assert dec.allowed is True
        assert dec.requires_approval is False

    for sensitive in (
        "sleep",
        "restart",
        "shutdown",
        "wifi_on",
        "wifi_off",
        "bluetooth_on",
        "bluetooth_off",
    ):
        dec = classify_system_control(sensitive)
        assert dec.allowed is True
        assert dec.tier == ActionTier.TIER_2_SYSTEM_MUTATE
        assert dec.requires_approval is True

    bad = classify_system_control("format_disk")
    assert bad.allowed is False
    assert bad.tier == ActionTier.TIER_3_BLOCKED


@pytest.mark.asyncio
async def test_system_control_denies_sensitive_without_confirm(tmp_path: Path) -> None:
    policy = PolicyEngine(PermissionsConfig(confirm_all_system_actions=False))
    audit = AuditLogger(data_dir=tmp_path / "data")
    reg = ToolRegistry(policy=policy, audit=audit)
    register_system_control_tools(reg, policy)

    async def deny_cb(_n: str, _r: str, _t: ActionTier, _a: dict[str, Any]) -> bool:
        return False

    ok, msg, dec = await reg.execute(
        "system_control",
        {"action": "shutdown"},
        session_id="sc1",
        channel="test",
        approval_cb=deny_cb,
    )
    assert ok is False
    assert dec.requires_approval is True
    assert "denied" in msg.lower()
