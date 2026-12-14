"""In-memory cooldown tracker for provider keys hitting 429/timeout failures."""

from __future__ import annotations

import time
from collections.abc import Callable


class CooldownRegistry:
    """Tracks temporary cooldown windows per (provider_name, key_label)."""

    def __init__(self, clock: Callable[[], float] | None = None) -> None:
        self._clock = clock or time.monotonic
        self._until: dict[tuple[str, str], float] = {}

    def mark_failed(self, provider: str, key_label: str, cooldown_seconds: float) -> None:
        """Put a specific provider key into cooldown for cooldown_seconds."""
        if cooldown_seconds <= 0:
            return
        self._until[(provider, key_label)] = self._clock() + cooldown_seconds

    def is_cooling_down(self, provider: str, key_label: str) -> bool:
        """Return True if the provider key is still inside its cooldown window."""
        return self.remaining_seconds(provider, key_label) > 0.0

    def remaining_seconds(self, provider: str, key_label: str) -> float:
        """Return seconds remaining in cooldown, pruning expired entries."""
        key = (provider, key_label)
        expires = self._until.get(key)
        if expires is None:
            return 0.0
        remaining = expires - self._clock()
        if remaining <= 0.0:
            self._until.pop(key, None)
            return 0.0
        return remaining

    def clear(self, provider: str | None = None) -> None:
        """Clear cooldown state for one provider or all providers."""
        if provider is None:
            self._until.clear()
            return
        for key in [k for k in self._until if k[0] == provider]:
            self._until.pop(key, None)
