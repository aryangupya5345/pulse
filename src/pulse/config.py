"""Configuration loading and validation for Pulse."""

from __future__ import annotations

import os
from enum import StrEnum
from pathlib import Path

import yaml
from pydantic import BaseModel, Field


class RuntimeMode(StrEnum):
    """Routing mode controlling local vs cloud model selection."""

    AUTO = "auto"
    LOCAL = "local"
    CLOUD = "cloud"


class ProviderKind(StrEnum):
    """Supported model provider protocols."""

    GEMINI = "gemini"
    OPENAI_COMPAT = "openai_compat"
    OLLAMA = "ollama"


class GatewayConfig(BaseModel):
    """Localhost HTTP/WebSocket daemon settings."""

    host: str = "127.0.0.1"
    port: int = 8765


class RoutingConfig(BaseModel):
    """Timing and routing defaults for the hybrid router."""

    default_mode: RuntimeMode = RuntimeMode.AUTO
    network_probe_interval_s: float = 10.0
    network_probe_timeout_s: float = 1.5
    cloud_connect_timeout_s: float = 3.0
    cloud_read_timeout_s: float = 30.0
    local_read_timeout_s: float = 120.0
    max_history_turns: int = 12


class PrivacyConfig(BaseModel):
    """Pre-cloud redaction and local-force rules."""

    redact_secrets_before_cloud: bool = True
    force_local_tags: list[str] = Field(
        default_factory=lambda: ["#local", "#private", "#offline"]
    )


class OllamaConfig(BaseModel):
    """On-demand local Ollama settings."""

    base_url: str = "http://127.0.0.1:11434"
    default_model: str = "qwen3:4b"
    keep_alive: str = "3m"
    load_on_startup: bool = False


class VoiceConfig(BaseModel):
    """Indian-accent optimized voice I/O configuration."""

    input_device: int | str | None = None
    sample_rate: int = 16000
    vad_min_rms: float = 0.0008
    far_field_vad_min_rms: float = 0.00055
    media_vad_min_rms: float = 0.0022
    media_peak_threshold: float = 0.015
    media_local_cmd_confidence: float = 0.86
    far_field_agc: bool = True
    media_echo_suppression: bool = True
    gossip_filter: bool = True
    fast_silence_duration_ms: int = 480
    silence_duration_ms: int = 750
    max_record_seconds: float = 15.0
    active_followup_seconds: float = 12.0
    tts_voice: str = "en-IN-NeerjaExpressiveNeural"
    tts_rate: str = "+10%"
    barge_in: bool = True
    barge_in_rms_threshold: float = 0.0045
    wake_phrases: list[str] = Field(default_factory=lambda: ["hey pulse", "ok pulse", "pulse"])
    custom_vocab: list[str] = Field(
        default_factory=lambda: [
            "Pulse",
            "Aryan",
            "WhatsApp",
            "YouTube",
            "Chrome",
            "VS Code",
            "PowerShell",
            "GitHub",
        ]
    )


class DesktopConfig(BaseModel):
    """Global desktop hotkeys for floating command bar and voice."""

    overlay_hotkey: str = "<alt>+<space>"
    voice_hotkey: str = "<ctrl>+<shift>+<space>"
    stop_hotkey: str = "<ctrl>+<shift>+x"


class TelegramConfig(BaseModel):
    """Remote Telegram bot polling & strict user allowlist."""

    allowed_user_ids: list[int] = Field(default_factory=list)
    poll_timeout_seconds: int = 25


class PulseSettings(BaseModel):
    """Top-level Pulse application settings."""

    gateway: GatewayConfig = Field(default_factory=GatewayConfig)
    routing: RoutingConfig = Field(default_factory=RoutingConfig)
    privacy: PrivacyConfig = Field(default_factory=PrivacyConfig)
    ollama: OllamaConfig = Field(default_factory=OllamaConfig)
    voice: VoiceConfig = Field(default_factory=VoiceConfig)
    desktop: DesktopConfig = Field(default_factory=DesktopConfig)
    telegram: TelegramConfig = Field(default_factory=TelegramConfig)


class ProviderSpec(BaseModel):
    """Declarative specification for one inference provider in the waterfall."""

    name: str
    kind: ProviderKind
    enabled: bool = True
    priority: int = 10
    base_url: str
    model: str
    fallback_model: str | None = None
    vault_keys: list[str] = Field(default_factory=list)
    env_vars: list[str] = Field(default_factory=list)
    cooldown_seconds: int = 60
    thinking_budget: int | None = None


class ProvidersConfig(BaseModel):
    """Collection of ordered inference providers."""

    providers: list[ProviderSpec] = Field(default_factory=list)

    def sorted_enabled(self) -> list[ProviderSpec]:
        """Return enabled providers ordered by ascending priority."""
        return sorted((p for p in self.providers if p.enabled), key=lambda p: p.priority)


def find_project_root(start: Path | None = None) -> Path:
    """Locate the Pulse repository root containing config/settings.yaml."""
    env_root = os.getenv("PULSE_ROOT")
    if env_root:
        candidate = Path(env_root).expanduser().resolve()
        if candidate.exists():
            return candidate

    current = (start or Path.cwd()).resolve()
    for path in (current, *current.parents):
        if (path / "config" / "settings.yaml").exists():
            return path

    package_root = Path(__file__).resolve().parents[2]
    if (package_root / "config" / "settings.yaml").exists():
        return package_root

    return current


def load_settings(root: Path | None = None) -> PulseSettings:
    """Load settings.yaml with environment overrides."""
    base = find_project_root(root)
    settings_path = base / "config" / "settings.yaml"
    if not settings_path.exists():
        settings = PulseSettings()
    else:
        raw = yaml.safe_load(settings_path.read_text(encoding="utf-8")) or {}
        settings = PulseSettings.model_validate(raw)

    env_mode = os.getenv("PULSE_MODE")
    if env_mode and env_mode.lower() in {m.value for m in RuntimeMode}:
        settings.routing.default_mode = RuntimeMode(env_mode.lower())
    env_host = os.getenv("PULSE_GATEWAY_HOST")
    if env_host:
        settings.gateway.host = env_host
    env_port = os.getenv("PULSE_GATEWAY_PORT")
    if env_port and env_port.isdigit():
        settings.gateway.port = int(env_port)

    return settings


def load_providers(root: Path | None = None) -> ProvidersConfig:
    """Load providers.yaml into validated ProviderSpec models."""
    base = find_project_root(root)
    providers_path = base / "config" / "providers.yaml"
    if not providers_path.exists():
        return ProvidersConfig()
    raw = yaml.safe_load(providers_path.read_text(encoding="utf-8")) or {}
    return ProvidersConfig.model_validate(raw)


def load_persona(name: str = "default", root: Path | None = None) -> str:
    """Load the system persona prompt from config/personas/<name>.md."""
    base = find_project_root(root)
    persona_path = base / "config" / "personas" / f"{name}.md"
    if persona_path.exists():
        return persona_path.read_text(encoding="utf-8").strip()
    return (
        "You are Pulse, a flash-fast personal AI assistant running locally on Windows. "
        "Be concise, accurate, and never fabricate executed actions."
    )
