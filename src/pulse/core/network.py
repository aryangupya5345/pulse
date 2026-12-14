"""Non-blocking background connectivity cache for zero-wait online detection."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable


async def default_tcp_probe(timeout_s: float) -> bool:
    """Check internet reachability via lightweight TCP handshake to public DNS endpoints."""
    targets = (("1.1.1.1", 443), ("8.8.8.8", 443))
    for host, port in targets:
        try:
            _, writer = await asyncio.wait_for(
                asyncio.open_connection(host, port),
                timeout=timeout_s,
            )
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()
            return True
        except Exception:
            continue
    return False


class NetworkMonitor:
    """Maintains an asynchronously refreshed connectivity boolean with 0ms query reads."""

    def __init__(
        self,
        probe_interval_s: float = 10.0,
        probe_timeout_s: float = 1.5,
        probe_fn: Callable[[float], Awaitable[bool]] | None = None,
    ) -> None:
        self._interval_s = probe_interval_s
        self._timeout_s = probe_timeout_s
        self._probe_fn: Callable[[float], Awaitable[bool]] = probe_fn or default_tcp_probe
        self._is_online: bool = True
        self._last_checked: float = 0.0
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()

    @property
    def is_online(self) -> bool:
        """Return cached internet availability instantaneously."""
        return self._is_online

    @property
    def last_checked_monotonic(self) -> float:
        """Monotonic timestamp of the most recent connectivity check."""
        return self._last_checked

    def mark_online(self) -> None:
        """Immediately update cached status after a successful network call."""
        self._is_online = True
        self._last_checked = time.monotonic()

    def mark_offline(self) -> None:
        """Immediately update cached status after a network failure."""
        self._is_online = False
        self._last_checked = time.monotonic()

    async def probe_now(self) -> bool:
        """Run a single connectivity probe and refresh cached state."""
        result = await self._probe_fn(self._timeout_s)
        self._is_online = result
        self._last_checked = time.monotonic()
        return result

    async def start(self) -> None:
        """Start the background periodic connectivity loop."""
        if self._task is not None and not self._task.done():
            return
        self._stop_event.clear()
        await self.probe_now()
        self._task = asyncio.create_task(self._run_loop(), name="pulse-network-monitor")

    async def stop(self) -> None:
        """Cancel and await the background connectivity loop."""
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self._interval_s)
            except TimeoutError:
                await self.probe_now()
