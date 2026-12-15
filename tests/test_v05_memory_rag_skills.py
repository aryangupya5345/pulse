"""Tests for v0.5.0 SQLite FTS5 memory, incremental RAG, and SKILL.md trigger matching."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from pulse.config import ProvidersConfig, PulseSettings
from pulse.core.agent import PulseEngine
from pulse.core.network import NetworkMonitor
from pulse.memory.rag import LocalRagIndex
from pulse.memory.skills import SkillsLoader
from pulse.memory.store import MemoryStore
from pulse.security.policy import PermissionsConfig, PolicyEngine
from pulse.security.vault import SecretVault


def test_memory_store_persists_turns_facts_and_fts_search(tmp_path: Path) -> None:
    db = tmp_path / "pulse.db"
    store = MemoryStore(db_path=db)
    store.remember_fact("city", "Bengaluru", "profile")
    store.append_turn("s1", "cli", "Where is my passport scan?", "In Documents/Travel.")

    reloaded = MemoryStore(db_path=db)
    facts = reloaded.recall_facts("Bengaluru")
    assert len(facts) == 1
    assert facts[0].value == "Bengaluru"

    hist = reloaded.search_history("passport")
    assert len(hist) >= 1
    assert "passport" in hist[0][2].lower()

    assert reloaded.forget_fact("city") is True
    assert reloaded.recall_facts("Bengaluru") == []


def test_local_rag_incremental_hashing_blocks_secrets_and_searches(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    note = docs / "project_alpha.md"
    note.write_text("Project Alpha deploys Pulse on Ryzen AI laptops cleanly.", encoding="utf-8")
    secret_env = docs / ".env"
    secret_env.write_text("GEMINI_API_KEY=should_never_index", encoding="utf-8")

    policy = PolicyEngine(PermissionsConfig(blocked_path_patterns=[".env"]))
    rag = LocalRagIndex(db_path=tmp_path / "pulse.db", policy=policy)

    s1 = rag.index_folder(docs)
    assert s1.indexed_files == 1
    assert s1.blocked_files == 1

    s2 = rag.index_folder(docs)
    assert s2.indexed_files == 0
    assert s2.skipped_unchanged == 1

    hits = rag.search("Ryzen")
    assert len(hits) == 1
    assert "Project Alpha" in hits[0].content
    assert rag.search("should_never_index") == []


def test_skills_loader_matches_relevant_skill_triggers(tmp_path: Path) -> None:
    sdir = tmp_path / "skills"
    (sdir / "yt_bridge").mkdir(parents=True)
    (sdir / "yt_bridge" / "SKILL.md").write_text(
        "---\nname: yt_bridge\ndescription: YT tool\ntriggers:\n  - yt status\n---\nRun yt check.",
        encoding="utf-8",
    )
    loader = SkillsLoader(skills_dir=sdir)
    assert len(loader.list_skills()) == 1
    matched = loader.match_for_query("please check yt status now")
    assert len(matched) == 1
    assert matched[0].name == "yt_bridge"
    assert loader.match_for_query("what is the weather") == []


@pytest.mark.asyncio
async def test_engine_injects_matched_skill_and_persists_turn(
    tmp_path: Path,
    sample_settings: PulseSettings,
    sample_providers: ProvidersConfig,
    fake_vault: SecretVault,
) -> None:
    fake_vault.set_secret("gemini", "gem-key")
    seen_system: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if "generativelanguage.googleapis.com" in str(request.url):
            import json

            body = json.loads(request.content.decode("utf-8"))
            seen_system.append(body["systemInstruction"]["parts"][0]["text"])
            sse = 'data: {"candidates":[{"content":{"parts":[{"text":"Checked."}]}}]}\n\n'
            return httpx.Response(200, text=sse)
        return httpx.Response(404)

    sdir = tmp_path / "skills"
    (sdir / "brief").mkdir(parents=True)
    (sdir / "brief" / "SKILL.md").write_text(
        "---\nname: brief\ntriggers:\n  - morning brief\n---\nUNIQUE_SKILL_MARKER",
        encoding="utf-8",
    )

    async def always_online(_: float) -> bool:
        return True

    engine = PulseEngine(
        settings=sample_settings,
        providers_cfg=sample_providers,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        vault=fake_vault,
        network=NetworkMonitor(probe_fn=always_online),
        skills=SkillsLoader(skills_dir=sdir),
        data_dir=tmp_path / "data",
    )
    res = await engine.run_turn("give me my morning brief", session_id="mem_s1")
    assert res.reply == "Checked."
    assert "UNIQUE_SKILL_MARKER" in seen_system[0]

    persisted = engine.memory.load_recent("mem_s1")
    assert len(persisted) == 2
