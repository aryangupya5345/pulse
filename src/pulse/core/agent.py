"""PulseEngine coordinates routing, Tier 0 execution, waterfall streaming, and sessions."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator

import httpx

from pulse.config import ProvidersConfig, PulseSettings, RuntimeMode, load_persona
from pulse.core.network import NetworkMonitor
from pulse.core.router import HybridRouter
from pulse.core.schemas import (
    ChatMessage,
    ChatResponse,
    ProviderHealth,
    RouteTier,
    StreamEvent,
)
from pulse.core.tier0 import Tier0Executor
from pulse.models.cooldown import CooldownRegistry
from pulse.models.providers import list_ollama_running, unload_ollama_models
from pulse.models.waterfall import WaterfallExecutor
from pulse.security.privacy import PrivacyGuard
from pulse.security.vault import SecretVault


class PulseEngine:
    """Core runtime brain handling routing, streaming generation, and session state."""

    def __init__(
        self,
        settings: PulseSettings,
        providers_cfg: ProvidersConfig,
        http_client: httpx.AsyncClient,
        vault: SecretVault | None = None,
        network: NetworkMonitor | None = None,
        cooldowns: CooldownRegistry | None = None,
        system_prompt: str | None = None,
    ) -> None:
        self.settings = settings
        self.providers_cfg = providers_cfg
        self.http_client = http_client
        self.vault = vault or SecretVault()
        self.network = network or NetworkMonitor(
            probe_interval_s=settings.routing.network_probe_interval_s,
            probe_timeout_s=settings.routing.network_probe_timeout_s,
        )
        self.cooldowns = cooldowns or CooldownRegistry()
        self.system_prompt = system_prompt or load_persona()
        self.tier0 = Tier0Executor()
        self.privacy = PrivacyGuard(
            force_local_tags=settings.privacy.force_local_tags,
            redact_secrets=settings.privacy.redact_secrets_before_cloud,
        )
        self.router = HybridRouter(privacy_guard=self.privacy, tier0=self.tier0)
        self.waterfall = WaterfallExecutor(
            http_client=self.http_client,
            settings=self.settings,
            providers_cfg=self.providers_cfg,
            vault=self.vault,
            cooldowns=self.cooldowns,
            network=self.network,
        )
        self._sessions: dict[str, list[ChatMessage]] = {}

    def get_history(self, session_id: str) -> list[ChatMessage]:
        """Return recent messages for a session."""
        return list(self._sessions.get(session_id, []))

    def clear_session(self, session_id: str) -> None:
        """Clear stored turns for a session."""
        self._sessions.pop(session_id, None)

    def provider_health(self) -> list[ProviderHealth]:
        """Return safe status summary for configured providers."""
        return self.waterfall.health_snapshot()

    async def unload_local_models(self) -> list[str]:
        """Unload any loaded Ollama models immediately to free system RAM."""
        return await unload_ollama_models(self.http_client, self.settings.ollama.base_url)

    async def running_local_models(self) -> list[str]:
        """Return names of currently loaded Ollama models."""
        return await list_ollama_running(self.http_client, self.settings.ollama.base_url)

    async def stream_turn(
        self,
        text: str,
        *,
        session_id: str = "default",
        mode: RuntimeMode | None = None,
    ) -> AsyncIterator[StreamEvent]:
        """Route and stream one user turn as StreamEvent frames."""
        active_mode = mode or self.settings.routing.default_mode
        decision = self.router.decide(
            text,
            mode=active_mode,
            is_online=self.network.is_online,
            has_cloud_keys=self.waterfall.has_ready_cloud_keys(),
        )

        if decision.tier == RouteTier.TIER0_INSTANT:
            t0 = time.perf_counter()
            cmd = decision.instant_command or "help"
            if cmd == "unload_local":
                unloaded = await self.unload_local_models()
                reply = (
                    f"Unloaded local model(s): {', '.join(unloaded)}"
                    if unloaded
                    else "No local Ollama models are currently loaded in RAM."
                )
            else:
                reply = self.tier0.execute_sync(cmd)

            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            yield StreamEvent(
                type="meta",
                tier=RouteTier.TIER0_INSTANT,
                provider="local-tier0",
                model="deterministic",
                routing_ms=round(decision.routing_ms, 2),
                redactions_count=decision.redactions_count,
            )
            yield StreamEvent(type="token", delta=reply)
            yield StreamEvent(
                type="done",
                tier=RouteTier.TIER0_INSTANT,
                provider="local-tier0",
                model="deterministic",
                latency_ms=elapsed_ms,
                routing_ms=round(decision.routing_ms, 2),
                redactions_count=decision.redactions_count,
            )
            return

        history = self._sessions.setdefault(session_id, [])
        user_msg = ChatMessage(role="user", content=decision.sanitized_text)
        window = [*history, user_msg]
        max_msgs = self.settings.routing.max_history_turns * 2
        if len(window) > max_msgs:
            window = window[-max_msgs:]

        if decision.tier == RouteTier.LOCAL_OLLAMA:
            stream = self.waterfall.stream_local_ollama(window, self.system_prompt)
        else:
            allow_fallback = active_mode != RuntimeMode.CLOUD
            stream = self.waterfall.stream_cloud_then_fallback(
                window,
                self.system_prompt,
                allow_ollama_fallback=allow_fallback,
            )

        collected: list[str] = []
        async for event in stream:
            if event.type == "meta":
                event.routing_ms = round(decision.routing_ms, 2)
                event.redactions_count = decision.redactions_count
            elif event.type == "token":
                collected.append(event.delta)
            elif event.type == "done":
                event.routing_ms = round(decision.routing_ms, 2)
                event.redactions_count = decision.redactions_count
                assistant_text = "".join(collected).strip()
                if assistant_text:
                    history.append(user_msg)
                    history.append(ChatMessage(role="assistant", content=assistant_text))
                    if len(history) > max_msgs:
                        del history[:-max_msgs]
            yield event

    async def run_turn(
        self,
        text: str,
        *,
        session_id: str = "default",
        mode: RuntimeMode | None = None,
    ) -> ChatResponse:
        """Execute one turn and return the complete aggregated ChatResponse."""
        chunks: list[str] = []
        tier = RouteTier.TIER0_INSTANT
        provider = "unknown"
        model = "unknown"
        latency_ms = 0.0
        routing_ms = 0.0
        redactions = 0

        async for event in self.stream_turn(text, session_id=session_id, mode=mode):
            if event.type == "meta":
                if event.tier is not None:
                    tier = event.tier
                if event.provider is not None:
                    provider = event.provider
                if event.model is not None:
                    model = event.model
                if event.routing_ms is not None:
                    routing_ms = event.routing_ms
                redactions = event.redactions_count
            elif event.type == "token":
                chunks.append(event.delta)
            elif event.type == "done":
                if event.tier is not None:
                    tier = event.tier
                if event.provider is not None:
                    provider = event.provider
                if event.model is not None:
                    model = event.model
                if event.latency_ms is not None:
                    latency_ms = event.latency_ms
                if event.routing_ms is not None:
                    routing_ms = event.routing_ms
                redactions = max(redactions, event.redactions_count)
            elif event.type == "error":
                raise RuntimeError(event.error or "Unknown execution error")

        return ChatResponse(
            reply="".join(chunks),
            tier=tier,
            provider=provider,
            model=model,
            latency_ms=latency_ms,
            routing_ms=routing_ms,
            redactions_count=redactions,
        )
