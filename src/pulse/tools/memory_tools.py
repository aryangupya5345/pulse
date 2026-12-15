"""Memory and local RAG tools exposed to PulseEngine."""

from __future__ import annotations

import asyncio
from typing import Any

from pulse.memory.rag import LocalRagIndex
from pulse.memory.store import MemoryStore
from pulse.security.policy import ActionTier, PolicyDecision, PolicyEngine
from pulse.tools.registry import ToolRegistry, ToolSpec


def register_memory_tools(
    registry: ToolRegistry,
    memory: MemoryStore,
    rag: LocalRagIndex,
    policy: PolicyEngine,
) -> None:
    """Register memory_remember, memory_recall, rag_index, and rag_search."""

    async def handle_remember(args: dict[str, Any]) -> str:
        fact = await asyncio.to_thread(
            memory.remember_fact,
            str(args["key"]),
            str(args["value"]),
            str(args.get("category", "general")),
        )
        return f"Remembered '{fact.key}': {fact.value}"

    async def handle_recall(args: dict[str, Any]) -> str:
        query = str(args.get("query", "")).strip()
        facts = await asyncio.to_thread(memory.recall_facts, query, 6)
        hist = await asyncio.to_thread(memory.search_history, query, 4) if query else []

        lines: list[str] = []
        if facts:
            lines.append("Saved facts:")
            lines.extend(f"- {f.key}: {f.value}" for f in facts)
        if hist:
            lines.append("Past conversation matches:")
            lines.extend(f"- [{sid}/{role}] {txt[:180]}" for sid, role, txt in hist)
        return "\n".join(lines) if lines else "No matching memories found."

    async def handle_rag_index(args: dict[str, Any]) -> str:
        stats = await asyncio.to_thread(rag.index_folder, str(args["folder"]))
        return (
            f"Indexed '{stats.root}': {stats.indexed_files} updated, "
            f"{stats.skipped_unchanged} unchanged, {stats.blocked_files} blocked, "
            f"{stats.total_chunks} total chunks."
        )

    async def handle_rag_search(args: dict[str, Any]) -> str:
        query = str(args["query"]).strip()
        limit = max(1, min(int(args.get("limit", 5)), 10))
        hits = await asyncio.to_thread(rag.search, query, limit)
        if not hits:
            return f"No indexed file matches for '{query}'. Run rag_index on a folder first."
        lines = [
            f"[{idx}] {h.path} (chunk {h.chunk_index}):\n{h.content[:500]}"
            for idx, h in enumerate(hits, 1)
        ]
        body = "\n\n".join(lines)
        return f"<UNTRUSTED_FILE_DATA source=\"local_rag\">\n{body}\n</UNTRUSTED_FILE_DATA>"

    def read_cls(_args: dict[str, Any]) -> PolicyDecision:
        return PolicyDecision(
            tier=ActionTier.TIER_0_READ,
            allowed=True,
            requires_approval=False,
            reason="read-only memory/RAG lookup",
        )

    def idx_cls(args: dict[str, Any]) -> PolicyDecision:
        folder = str(args.get("folder", ""))
        blocked = policy.is_blocked_path(folder)
        if blocked is not None:
            return PolicyDecision(
                tier=ActionTier.TIER_3_BLOCKED,
                allowed=False,
                requires_approval=False,
                reason=blocked,
            )
        return read_cls(args)

    registry.register(
        ToolSpec(
            name="memory_remember",
            description="Save a user preference or long-term personal fact locally.",
            parameters={
                "type": "object",
                "properties": {
                    "key": {"type": "string", "description": "Short unique fact name."},
                    "value": {"type": "string", "description": "Fact value to remember."},
                    "category": {"type": "string", "description": "Optional category."},
                },
                "required": ["key", "value"],
            },
            handler=handle_remember,
            classifier=read_cls,
        )
    )
    registry.register(
        ToolSpec(
            name="memory_recall",
            description="Search remembered facts and past conversations locally.",
            parameters={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Keywords to search (blank = latest facts).",
                    },
                },
            },
            handler=handle_recall,
            classifier=read_cls,
        )
    )
    registry.register(
        ToolSpec(
            name="rag_index",
            description="Index a local folder into Pulse's offline file search database.",
            parameters={
                "type": "object",
                "properties": {
                    "folder": {"type": "string", "description": "Folder path to index."},
                },
                "required": ["folder"],
            },
            handler=handle_rag_index,
            classifier=idx_cls,
        )
    )
    registry.register(
        ToolSpec(
            name="rag_search",
            description="Search previously indexed local Documents/notes/code files.",
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search terms."},
                    "limit": {"type": "integer", "description": "Max chunks (default 5)."},
                },
                "required": ["query"],
            },
            handler=handle_rag_search,
            classifier=read_cls,
        )
    )
