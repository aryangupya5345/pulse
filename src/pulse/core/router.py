"""Sub-10ms deterministic hybrid router deciding Tier 0 vs Local vs Cloud Flash."""

from __future__ import annotations

import time

from pulse.config import RuntimeMode
from pulse.core.schemas import RouteDecision, RouteTier
from pulse.core.tier0 import Tier0Executor
from pulse.security.privacy import PrivacyGuard


class HybridRouter:
    """Zero-LLM deterministic router with privacy enforcement and offline awareness."""

    def __init__(
        self,
        privacy_guard: PrivacyGuard | None = None,
        tier0: Tier0Executor | None = None,
    ) -> None:
        self._privacy = privacy_guard or PrivacyGuard()
        self._tier0 = tier0 or Tier0Executor()

    def decide(
        self,
        text: str,
        *,
        mode: RuntimeMode,
        is_online: bool,
        has_cloud_keys: bool,
    ) -> RouteDecision:
        """Classify a prompt into Tier 0, Local Ollama, or Cloud Flash in <10 ms."""
        t0 = time.perf_counter()

        privacy = self._privacy.inspect(text)
        instant_cmd = self._tier0.match(privacy.sanitized_text)
        if instant_cmd is not None:
            return RouteDecision(
                tier=RouteTier.TIER0_INSTANT,
                reason=f"tier0:{instant_cmd}",
                sanitized_text=privacy.sanitized_text,
                redactions_count=privacy.redactions_count,
                routing_ms=(time.perf_counter() - t0) * 1000.0,
                instant_command=instant_cmd,
            )

        if privacy.force_local:
            return RouteDecision(
                tier=RouteTier.LOCAL_OLLAMA,
                reason=",".join(privacy.reasons) or "privacy_local",
                sanitized_text=privacy.sanitized_text,
                redactions_count=privacy.redactions_count,
                routing_ms=(time.perf_counter() - t0) * 1000.0,
            )

        if mode == RuntimeMode.LOCAL:
            return RouteDecision(
                tier=RouteTier.LOCAL_OLLAMA,
                reason="mode:local",
                sanitized_text=privacy.sanitized_text,
                redactions_count=privacy.redactions_count,
                routing_ms=(time.perf_counter() - t0) * 1000.0,
            )

        if mode == RuntimeMode.CLOUD:
            return RouteDecision(
                tier=RouteTier.CLOUD_FLASH,
                reason="mode:cloud",
                sanitized_text=privacy.sanitized_text,
                redactions_count=privacy.redactions_count,
                routing_ms=(time.perf_counter() - t0) * 1000.0,
            )

        if not has_cloud_keys:
            return RouteDecision(
                tier=RouteTier.LOCAL_OLLAMA,
                reason="auto:no_cloud_keys",
                sanitized_text=privacy.sanitized_text,
                redactions_count=privacy.redactions_count,
                routing_ms=(time.perf_counter() - t0) * 1000.0,
            )

        if not is_online:
            return RouteDecision(
                tier=RouteTier.LOCAL_OLLAMA,
                reason="auto:offline",
                sanitized_text=privacy.sanitized_text,
                redactions_count=privacy.redactions_count,
                routing_ms=(time.perf_counter() - t0) * 1000.0,
            )

        return RouteDecision(
            tier=RouteTier.CLOUD_FLASH,
            reason="auto:online_flash",
            sanitized_text=privacy.sanitized_text,
            redactions_count=privacy.redactions_count,
            routing_ms=(time.perf_counter() - t0) * 1000.0,
        )
