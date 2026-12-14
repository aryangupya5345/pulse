"""Multi-API waterfall orchestrator with cooldown failover, tool forwarding, and Ollama fallback."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from typing import Any

import httpx

from pulse.config import ProviderKind, ProvidersConfig, ProviderSpec, PulseSettings
from pulse.core.network import NetworkMonitor
from pulse.core.schemas import (
    ChatMessage,
    ProviderHealth,
    RouteTier,
    StreamEvent,
    ToolCallRequest,
)
from pulse.models.cooldown import CooldownRegistry
from pulse.models.providers import (
    AuthenticationError,
    ModelChunk,
    ProviderError,
    ProviderUnavailableError,
    RateLimitError,
    stream_gemini,
    stream_ollama,
    stream_openai_compat,
)
from pulse.security.vault import SecretVault


class WaterfallExecutor:
    """Executes single-step model calls across prioritized cloud keys with failover."""

    def __init__(
        self,
        http_client: httpx.AsyncClient,
        settings: PulseSettings,
        providers_cfg: ProvidersConfig,
        vault: SecretVault,
        cooldowns: CooldownRegistry,
        network: NetworkMonitor,
    ) -> None:
        self._client = http_client
        self._settings = settings
        self._providers_cfg = providers_cfg
        self._vault = vault
        self._cooldowns = cooldowns
        self._network = network

    def has_ready_cloud_keys(self) -> bool:
        """Return True if at least one enabled cloud provider has an active non-cooling key."""
        for spec in self._providers_cfg.sorted_enabled():
            if spec.kind == ProviderKind.OLLAMA:
                continue
            for key_label, _ in self._vault.resolve_provider_keys(spec):
                if not self._cooldowns.is_cooling_down(spec.name, key_label):
                    return True
        return False

    def health_snapshot(self) -> list[ProviderHealth]:
        """Return safe status metadata for all enabled providers."""
        items: list[ProviderHealth] = []
        for spec in self._providers_cfg.sorted_enabled():
            if spec.kind == ProviderKind.OLLAMA:
                items.append(
                    ProviderHealth(
                        name=spec.name,
                        kind=spec.kind,
                        enabled=spec.enabled,
                        model=self._settings.ollama.default_model,
                        keys_configured=1,
                        in_cooldown=False,
                        cooldown_remaining_s=0.0,
                    )
                )
                continue

            keys = self._vault.resolve_provider_keys(spec)
            remaining = [
                self._cooldowns.remaining_seconds(spec.name, label)
                for label, _ in keys
            ]
            all_cooling = bool(keys) and all(r > 0.0 for r in remaining)
            min_rem = min((r for r in remaining if r > 0.0), default=0.0)
            items.append(
                ProviderHealth(
                    name=spec.name,
                    kind=spec.kind,
                    enabled=spec.enabled,
                    model=spec.model,
                    keys_configured=len(keys),
                    in_cooldown=all_cooling,
                    cooldown_remaining_s=round(min_rem, 1),
                )
            )
        return items

    async def stream_cloud_then_fallback(
        self,
        messages: list[ChatMessage],
        system_prompt: str,
        *,
        gemini_tools: list[dict[str, Any]] | None = None,
        openai_tools: list[dict[str, Any]] | None = None,
        allow_ollama_fallback: bool = True,
    ) -> AsyncIterator[tuple[StreamEvent | None, ToolCallRequest | None]]:
        """Stream from highest-priority cloud key, yielding StreamEvents and ToolCallRequests."""
        t0 = time.perf_counter()
        cloud_timeout = httpx.Timeout(
            connect=self._settings.routing.cloud_connect_timeout_s,
            read=self._settings.routing.cloud_read_timeout_s,
            write=10.0,
            pool=5.0,
        )
        errors: list[str] = []

        for spec in self._providers_cfg.sorted_enabled():
            if spec.kind == ProviderKind.OLLAMA:
                continue
            keys = self._vault.resolve_provider_keys(spec)
            for key_label, secret in keys:
                if self._cooldowns.is_cooling_down(spec.name, key_label):
                    continue

                emitted_meta = False
                used_model = spec.model
                try:
                    async for chunk in self._stream_single_cloud(
                        spec,
                        secret,
                        messages,
                        system_prompt,
                        cloud_timeout,
                        gemini_tools=gemini_tools,
                        openai_tools=openai_tools,
                    ):
                        used_model = chunk.model
                        if not emitted_meta:
                            emitted_meta = True
                            self._network.mark_online()
                            yield (
                                StreamEvent(
                                    type="meta",
                                    tier=RouteTier.CLOUD_FLASH,
                                    provider=spec.name,
                                    model=used_model,
                                ),
                                None,
                            )
                        if chunk.text:
                            yield StreamEvent(type="token", delta=chunk.text), None
                        if chunk.tool_call is not None:
                            yield None, chunk.tool_call

                    if not emitted_meta:
                        yield (
                            StreamEvent(
                                type="meta",
                                tier=RouteTier.CLOUD_FLASH,
                                provider=spec.name,
                                model=used_model,
                            ),
                            None,
                        )
                    yield (
                        StreamEvent(
                            type="done",
                            tier=RouteTier.CLOUD_FLASH,
                            provider=spec.name,
                            model=used_model,
                            latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                        ),
                        None,
                    )
                    return
                except RateLimitError as exc:
                    cooldown = exc.retry_after_s or float(spec.cooldown_seconds)
                    self._cooldowns.mark_failed(spec.name, key_label, cooldown)
                    errors.append(f"{spec.name}({key_label}) rate-limited")
                    if emitted_meta:
                        yield StreamEvent(type="error", error=str(exc)), None
                        return
                except AuthenticationError as exc:
                    self._cooldowns.mark_failed(spec.name, key_label, 300.0)
                    errors.append(f"{spec.name}({key_label}) auth failed")
                    if emitted_meta:
                        yield StreamEvent(type="error", error=str(exc)), None
                        return
                except ProviderError as exc:
                    self._cooldowns.mark_failed(spec.name, key_label, 15.0)
                    errors.append(f"{spec.name}({key_label}) unavailable: {exc}")
                    if emitted_meta:
                        yield StreamEvent(type="error", error=str(exc)), None
                        return

        if allow_ollama_fallback:
            async for item in self.stream_local_ollama(
                messages, system_prompt, openai_tools=openai_tools, t0=t0
            ):
                yield item
            return

        detail = "; ".join(errors) if errors else "No cloud API keys configured."
        yield (
            StreamEvent(
                type="error",
                error=f"All cloud providers failed or unavailable ({detail}).",
            ),
            None,
        )

    async def stream_local_ollama(
        self,
        messages: list[ChatMessage],
        system_prompt: str,
        *,
        openai_tools: list[dict[str, Any]] | None = None,
        t0: float | None = None,
    ) -> AsyncIterator[tuple[StreamEvent | None, ToolCallRequest | None]]:
        """Stream from on-demand local Ollama runtime."""
        start = t0 if t0 is not None else time.perf_counter()
        local_timeout = httpx.Timeout(
            connect=3.0,
            read=self._settings.routing.local_read_timeout_s,
            write=10.0,
            pool=5.0,
        )
        emitted_meta = False
        used_model = self._settings.ollama.default_model
        try:
            async for chunk in stream_ollama(
                self._client,
                self._settings.ollama,
                messages,
                system_prompt,
                local_timeout,
                openai_tools=openai_tools,
            ):
                used_model = chunk.model
                if not emitted_meta:
                    emitted_meta = True
                    yield (
                        StreamEvent(
                            type="meta",
                            tier=RouteTier.LOCAL_OLLAMA,
                            provider="ollama",
                            model=used_model,
                        ),
                        None,
                    )
                if chunk.text:
                    yield StreamEvent(type="token", delta=chunk.text), None
                if chunk.tool_call is not None:
                    yield None, chunk.tool_call

            if not emitted_meta:
                yield (
                    StreamEvent(
                        type="meta",
                        tier=RouteTier.LOCAL_OLLAMA,
                        provider="ollama",
                        model=used_model,
                    ),
                    None,
                )
            yield (
                StreamEvent(
                    type="done",
                    tier=RouteTier.LOCAL_OLLAMA,
                    provider="ollama",
                    model=used_model,
                    latency_ms=round((time.perf_counter() - start) * 1000.0, 2),
                ),
                None,
            )
        except ProviderUnavailableError as exc:
            yield StreamEvent(type="error", error=str(exc)), None

    def _stream_single_cloud(
        self,
        spec: ProviderSpec,
        api_key: str,
        messages: list[ChatMessage],
        system_prompt: str,
        timeout: httpx.Timeout,
        *,
        gemini_tools: list[dict[str, Any]] | None = None,
        openai_tools: list[dict[str, Any]] | None = None,
    ) -> AsyncIterator[ModelChunk]:
        if spec.kind == ProviderKind.GEMINI:
            return stream_gemini(
                self._client,
                spec,
                api_key,
                messages,
                system_prompt,
                timeout,
                gemini_tools=gemini_tools,
            )
        return stream_openai_compat(
            self._client,
            spec,
            api_key,
            messages,
            system_prompt,
            timeout,
            openai_tools=openai_tools,
        )
