"""Tests for Tier 0 instant matching and sub-10ms HybridRouter."""

from __future__ import annotations

from pulse.config import RuntimeMode
from pulse.core.router import HybridRouter
from pulse.core.schemas import RouteTier
from pulse.core.tier0 import Tier0Executor


def test_tier0_matches_shortcuts_without_hijacking_conceptual_questions() -> None:
    t0 = Tier0Executor()
    assert t0.match("what time is it") == "time"
    assert t0.match("today's date?") == "date"
    assert t0.match("check system status") == "system_stats"
    assert t0.match("ram usage") == "system_stats"
    assert t0.match("unload models") == "unload_local"
    assert t0.match("help") == "help"

    # Conceptual questions must NOT be captured by Tier 0
    assert t0.match("explain how RAM and virtual memory work") is None
    assert t0.match("what is the time complexity of merge sort?") is None


def test_tier0_executes_system_stats() -> None:
    t0 = Tier0Executor()
    stats = t0.execute_sync("system_stats")
    assert "CPU:" in stats
    assert "RAM:" in stats
    assert "Disk (C:):" in stats


def test_hybrid_router_decisions_are_fast_and_accurate() -> None:
    router = HybridRouter()

    d_t0 = router.decide("time", mode=RuntimeMode.AUTO, is_online=True, has_cloud_keys=True)
    assert d_t0.tier == RouteTier.TIER0_INSTANT
    assert d_t0.routing_ms < 20.0

    d_online = router.decide(
        "summarize latest space news", mode=RuntimeMode.AUTO, is_online=True, has_cloud_keys=True
    )
    assert d_online.tier == RouteTier.CLOUD_FLASH

    d_offline = router.decide(
        "summarize latest space news", mode=RuntimeMode.AUTO, is_online=False, has_cloud_keys=True
    )
    assert d_offline.tier == RouteTier.LOCAL_OLLAMA
    assert d_offline.reason == "auto:offline"

    d_private = router.decide(
        "#local draft my private journal",
        mode=RuntimeMode.CLOUD,
        is_online=True,
        has_cloud_keys=True,
    )
    assert d_private.tier == RouteTier.LOCAL_OLLAMA

    d_nokey = router.decide(
        "hello", mode=RuntimeMode.AUTO, is_online=True, has_cloud_keys=False
    )
    assert d_nokey.tier == RouteTier.LOCAL_OLLAMA
