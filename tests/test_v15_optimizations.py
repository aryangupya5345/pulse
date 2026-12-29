"""Tests for v1.5.0 optimizations: WAL SQLite, vault cache, tool scoping, Tier 0, skill mtime."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pulse.core.db import connect_sqlite
from pulse.core.tier0 import Tier0Executor
from pulse.memory.skills import SkillsLoader
from pulse.security.audit import AuditLogger
from pulse.security.policy import ActionTier, PolicyDecision, PolicyEngine
from pulse.security.vault import SecretVault
from pulse.tools.registry import ToolRegistry, ToolSpec


class _CountingKeyring:
    def __init__(self) -> None:
        self.store: dict[tuple[str, str], str] = {}
        self.get_calls = 0

    def get_password(self, service_name: str, username: str) -> str | None:
        self.get_calls += 1
        return self.store.get((service_name, username))

    def set_password(self, service_name: str, username: str, password: str) -> None:
        self.store[(service_name, username)] = password

    def delete_password(self, service_name: str, username: str) -> None:
        self.store.pop((service_name, username), None)


def test_sqlite_wal_mode_enabled(tmp_path: Path) -> None:
    db = tmp_path / "test_wal.db"
    with connect_sqlite(db) as conn:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    assert str(mode).lower() == "wal"


def test_secret_vault_caches_lookups_and_invalidates_on_write() -> None:
    backend = _CountingKeyring()
    backend.store[("pulse-agent", "gemini")] = "cached-key-1"
    vault = SecretVault(backend=backend, cache_ttl_s=60.0)

    assert vault.get_secret("gemini") == "cached-key-1"
    assert vault.get_secret("gemini") == "cached-key-1"
    assert backend.get_calls == 1

    vault.set_secret("gemini", "updated-key-2")
    assert vault.get_secret("gemini") == "updated-key-2"
    assert backend.get_calls == 1

    vault.delete_secret("gemini")
    assert vault.get_secret("gemini") is None


def test_domain_scoped_tool_selection_shrinks_schema(tmp_path: Path) -> None:
    reg = ToolRegistry(policy=PolicyEngine(), audit=AuditLogger(data_dir=tmp_path / "data"))

    async def noop(_args: dict[str, Any]) -> str:
        return "ok"

    def allow(_args: dict[str, Any]) -> PolicyDecision:
        return PolicyDecision(
            tier=ActionTier.TIER_0_READ, allowed=True, requires_approval=False, reason="ok"
        )

    for name in (
        "system_control",
        "app_open",
        "browser_navigate",
        "rag_search",
        "fs_read",
        "send_message",
    ):
        reg.register(
            ToolSpec(
                name=name,
                description=name,
                parameters={"type": "object"},
                handler=noop,
                classifier=allow,
            )
        )

    subset = reg.select_for_query("set volume to 40")
    assert subset is not None
    assert "system_control" in subset
    assert "rag_search" not in subset
    assert "browser_navigate" not in subset
    assert len(subset) < len(reg.names())

    assert reg.select_for_query("tell me a joke about cats") is None


def test_expanded_tier0_matches_single_intents_only() -> None:
    t0 = Tier0Executor()
    assert t0.match("Hey Pulse, set volume to 40%") == "sys:volume_set:40"
    assert t0.match("brightness 70") == "sys:brightness_set:70"
    assert t0.match("mute") == "sys:volume_mute"
    assert t0.match("dark mode") == "sys:theme_dark"
    assert t0.match("forward 10 seconds") == "media:forward_10"
    assert t0.match("10 seconds back") == "media:backward_10"
    assert t0.match("new tab") == "win:new_tab"
    assert t0.match("close photo") == "win:press_escape"

    # Compound / multi-step requests MUST still go to the LLM planner!
    assert t0.match("open Brave and mute the video") is None
    assert t0.match("explain how dark mode saves OLED battery") is None


def test_skills_loader_cache_hot_reloads_on_change(tmp_path: Path) -> None:
    sdir = tmp_path / "skills"
    (sdir / "demo").mkdir(parents=True)
    sf = sdir / "demo" / "SKILL.md"
    sf.write_text("---\nname: demo\ntriggers:\n  - alpha\n---\nBody v1", encoding="utf-8")

    loader = SkillsLoader(skills_dir=sdir)
    assert loader.match_for_query("run alpha")[0].body == "Body v1"
    # Second call uses cache
    assert loader.match_for_query("run alpha")[0].body == "Body v1"

    sf.write_text("---\nname: demo\ntriggers:\n  - beta\n---\nBody v2", encoding="utf-8")
    # Bump mtime explicitly in case filesystem granularity is coarse
    import os

    st = sf.stat()
    os.utime(sf, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    assert loader.match_for_query("run alpha") == []
    assert loader.match_for_query("run beta")[0].body == "Body v2"
