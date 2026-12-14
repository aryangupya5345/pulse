"""Shared test fixtures for Pulse v0.1.0."""

from __future__ import annotations

import pytest

from pulse.config import (
    OllamaConfig,
    ProviderKind,
    ProvidersConfig,
    ProviderSpec,
    PulseSettings,
)
from pulse.security.vault import SecretVault


class InMemoryKeyring:
    """In-memory KeyringBackend fake so tests never mutate OS credentials."""

    def __init__(self) -> None:
        self._store: dict[tuple[str, str], str] = {}

    def get_password(self, service_name: str, username: str) -> str | None:
        return self._store.get((service_name, username))

    def set_password(self, service_name: str, username: str, password: str) -> None:
        self._store[(service_name, username)] = password

    def delete_password(self, service_name: str, username: str) -> None:
        from keyring.errors import PasswordDeleteError

        key = (service_name, username)
        if key not in self._store:
            raise PasswordDeleteError("not found")
        del self._store[key]


@pytest.fixture
def fake_vault() -> SecretVault:
    """Return a SecretVault backed by an isolated in-memory keyring."""
    return SecretVault(backend=InMemoryKeyring())


@pytest.fixture
def sample_settings() -> PulseSettings:
    """Return default PulseSettings tuned for fast unit tests."""
    return PulseSettings(
        ollama=OllamaConfig(
            base_url="http://127.0.0.1:11434",
            default_model="qwen3:4b",
            keep_alive="3m",
            load_on_startup=False,
        )
    )


@pytest.fixture
def sample_providers() -> ProvidersConfig:
    """Return a Gemini -> Groq -> Ollama provider waterfall config."""
    return ProvidersConfig(
        providers=[
            ProviderSpec(
                name="gemini",
                kind=ProviderKind.GEMINI,
                enabled=True,
                priority=1,
                base_url="https://generativelanguage.googleapis.com/v1beta",
                model="gemini-2.5-flash",
                fallback_model="gemini-2.5-flash-lite",
                vault_keys=["gemini", "gemini_2"],
                env_vars=["GEMINI_API_KEY"],
                cooldown_seconds=60,
            ),
            ProviderSpec(
                name="groq",
                kind=ProviderKind.OPENAI_COMPAT,
                enabled=True,
                priority=2,
                base_url="https://api.groq.com/openai/v1",
                model="llama-3.3-70b-versatile",
                vault_keys=["groq"],
                env_vars=["GROQ_API_KEY"],
                cooldown_seconds=60,
            ),
            ProviderSpec(
                name="ollama",
                kind=ProviderKind.OLLAMA,
                enabled=True,
                priority=99,
                base_url="http://127.0.0.1:11434",
                model="qwen3:4b",
                cooldown_seconds=15,
            ),
        ]
    )
