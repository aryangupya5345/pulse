"""Live web search waterfall (Tavily -> DuckDuckGo zero-key) and SSRF-safe page reader."""

from __future__ import annotations

import asyncio
import html
import re
from typing import Any

import httpx

from pulse.security.policy import ActionTier, PolicyDecision, PolicyEngine
from pulse.security.vault import SecretVault
from pulse.tools.registry import ToolRegistry, ToolSpec

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\n{3,}")


def _fence_web(text: str, source: str) -> str:
    return (
        f"<UNTRUSTED_WEB_DATA source=\"{source}\">\n"
        f"{text}\n"
        "</UNTRUSTED_WEB_DATA>"
    )


async def _tavily_search(
    client: httpx.AsyncClient, api_key: str, query: str, max_results: int
) -> str | None:
    resp = await client.post(
        "https://api.tavily.com/search",
        json={
            "api_key": api_key,
            "query": query,
            "max_results": max_results,
            "include_answer": True,
        },
        timeout=httpx.Timeout(10.0),
    )
    if resp.status_code >= 400:
        return None
    data = resp.json()
    lines: list[str] = []
    answer = data.get("answer")
    if isinstance(answer, str) and answer.strip():
        lines.append(f"Summary: {answer.strip()}\n")
    for idx, item in enumerate(data.get("results", [])[:max_results], start=1):
        title = item.get("title", "Untitled")
        url = item.get("url", "")
        content = str(item.get("content", "")).strip()
        lines.append(f"{idx}. {title}\n   URL: {url}\n   {content}")
    return "\n".join(lines) if lines else None


def _ddg_search_sync(query: str, max_results: int) -> list[dict[str, Any]]:
    from ddgs import DDGS

    with DDGS() as ddgs:
        return list(ddgs.text(query, max_results=max_results))


def register_web_tools(
    registry: ToolRegistry,
    http_client: httpx.AsyncClient,
    vault: SecretVault,
    policy: PolicyEngine,
) -> None:
    """Register web_search and web_fetch tools into ToolRegistry."""

    async def handle_web_search(args: dict[str, Any]) -> str:
        query = str(args["query"]).strip()
        max_results = max(1, min(int(args.get("max_results", 5)), 10))

        tavily_key = vault.get_secret("tavily")
        if tavily_key:
            try:
                tavily_out = await _tavily_search(http_client, tavily_key, query, max_results)
                if tavily_out:
                    return _fence_web(tavily_out, "tavily")
            except Exception:
                pass

        results = await asyncio.to_thread(_ddg_search_sync, query, max_results)
        if not results:
            return f"No web search results found for: {query}"

        lines: list[str] = []
        for idx, item in enumerate(results, start=1):
            title = str(item.get("title", "Untitled")).strip()
            href = str(item.get("href", item.get("url", ""))).strip()
            body = str(item.get("body", item.get("snippet", ""))).strip()
            lines.append(f"{idx}. {title}\n   URL: {href}\n   {body}")
        return _fence_web("\n".join(lines), "duckduckgo")

    async def handle_web_fetch(args: dict[str, Any]) -> str:
        url = str(args["url"]).strip()
        err = policy.validate_external_url(url)
        if err is not None:
            raise ValueError(err)

        max_chars = max(500, min(int(args.get("max_chars", 7000)), 12000))
        resp = await http_client.get(
            url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) PulseAgent/0.2"},
            timeout=httpx.Timeout(12.0),
        )
        resp.raise_for_status()
        raw_html = resp.text
        import trafilatura

        extracted = await asyncio.to_thread(
            trafilatura.extract,
            raw_html,
            include_links=True,
            include_tables=True,
        )
        if not extracted:
            stripped = _HTML_TAG_RE.sub(" ", html.unescape(raw_html))
            extracted = _WS_RE.sub("\n\n", " ".join(stripped.split()))

        text = (extracted or "").strip()
        if not text:
            return f"Fetched {url} (HTTP {resp.status_code}), but no readable text was extracted."
        if len(text) > max_chars:
            text = text[:max_chars] + "\n...[truncated]"
        return _fence_web(f"URL: {url}\n\n{text}", url)

    def read_tier(_args: dict[str, Any]) -> PolicyDecision:
        return PolicyDecision(
            tier=ActionTier.TIER_0_READ,
            allowed=True,
            requires_approval=False,
            reason="read-only web lookup",
        )

    def fetch_classifier(args: dict[str, Any]) -> PolicyDecision:
        url = str(args.get("url", ""))
        err = policy.validate_external_url(url)
        if err is not None:
            return PolicyDecision(
                tier=ActionTier.TIER_3_BLOCKED,
                allowed=False,
                requires_approval=False,
                reason=err,
            )
        return read_tier(args)

    registry.register(
        ToolSpec(
            name="web_search",
            description="Search the live web for current facts, news, docs, or answers.",
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search query string."},
                    "max_results": {
                        "type": "integer",
                        "description": "Number of results (1-10, default 5).",
                    },
                },
                "required": ["query"],
            },
            handler=handle_web_search,
            classifier=read_tier,
        )
    )

    registry.register(
        ToolSpec(
            name="web_fetch",
            description="Fetch a public webpage URL and extract its readable text content.",
            parameters={
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "Public http/https URL to read."},
                    "max_chars": {
                        "type": "integer",
                        "description": "Max characters to return (default 7000).",
                    },
                },
                "required": ["url"],
            },
            handler=handle_web_fetch,
            classifier=fetch_classifier,
        )
    )
