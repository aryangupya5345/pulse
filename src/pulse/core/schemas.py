"""Shared Pydantic schemas for Pulse routing, gateway, and streaming."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field

from pulse.config import ProviderKind, RuntimeMode


class RouteTier(StrEnum):
    """Execution tier selected by the hybrid router."""

    TIER0_INSTANT = "tier0_instant"
    LOCAL_OLLAMA = "local_ollama"
    CLOUD_FLASH = "cloud_flash"


class ChatMessage(BaseModel):
    """Single message in a conversation session."""

    role: Literal["system", "user", "assistant"]
    content: str
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))


class RouteDecision(BaseModel):
    """Result of sub-10ms deterministic hybrid routing."""

    tier: RouteTier
    reason: str
    sanitized_text: str
    redactions_count: int = 0
    routing_ms: float = 0.0
    instant_command: str | None = None


class ChatRequest(BaseModel):
    """HTTP/WebSocket inbound chat payload."""

    text: str = Field(min_length=1, max_length=32000)
    session_id: str = "default"
    mode: RuntimeMode | None = None


class StreamEvent(BaseModel):
    """Single streaming frame emitted to CLI / Overlay / Web UI / Telegram."""

    type: Literal["meta", "token", "done", "error"]
    delta: str = ""
    tier: RouteTier | None = None
    provider: str | None = None
    model: str | None = None
    latency_ms: float | None = None
    routing_ms: float | None = None
    redactions_count: int = 0
    error: str | None = None


class ChatResponse(BaseModel):
    """Complete response returned by non-streaming endpoints."""

    reply: str
    tier: RouteTier
    provider: str
    model: str
    latency_ms: float
    routing_ms: float
    redactions_count: int = 0


class ProviderHealth(BaseModel):
    """Safe provider status view with zero secret material."""

    name: str
    kind: ProviderKind
    enabled: bool
    model: str
    keys_configured: int
    in_cooldown: bool
    cooldown_remaining_s: float
