"""Windows Credential Manager + .env secret resolution without leaking keys."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Protocol

import keyring
from keyring.errors import PasswordDeleteError

from pulse.config import ProviderSpec, find_project_root

SERVICE_NAME = "pulse-agent"
KNOWN_VAULT_SLOTS = (
    "gemini",
    "gemini_2",
    "gemini_3",
    "groq",
    "groq_2",
    "cerebras",
    "openrouter",
    "tavily",
    "telegram",
    "deepgram",
    "sarvam",
)


class KeyringBackend(Protocol):
    """Minimal keyring protocol for clean testing and DI."""

    def get_password(self, service_name: str, username: str) -> str | None: ...

    def set_password(self, service_name: str, username: str, password: str) -> None: ...

    def delete_password(self, service_name: str, username: str) -> None: ...


def mask_secret(secret: str) -> str:
    """Return a masked representation showing at most the last 4 characters."""
    cleaned = secret.strip()
    if len(cleaned) <= 4:
        return "****"
    return f"***{cleaned[-4:]}"


def load_dotenv_map(env_path: Path | None = None) -> dict[str, str]:
    """Parse key=value pairs from a local .env file without mutating os.environ."""
    path = env_path or (find_project_root() / ".env")
    if not path.exists():
        return {}

    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        clean_key = key.strip()
        clean_val = val.strip().strip('"').strip("'")
        if clean_key and clean_val:
            values[clean_key] = clean_val
    return values


class SecretVault:
    """Manages API keys safely using OS keyring with .env/environment fallback."""

    def __init__(
        self,
        backend: KeyringBackend | None = None,
        dotenv_path: Path | None = None,
    ) -> None:
        self._backend: KeyringBackend = backend if backend is not None else keyring
        self._dotenv_path = dotenv_path

    def set_secret(self, name: str, value: str) -> None:
        """Store a non-empty secret in the OS credential vault."""
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Secret value cannot be empty.")
        self._backend.set_password(SERVICE_NAME, name.strip(), cleaned)

    def get_secret(self, name: str) -> str | None:
        """Retrieve a secret from the OS credential vault, or None if missing."""
        try:
            value = self._backend.get_password(SERVICE_NAME, name.strip())
        except Exception:
            return None
        return value.strip() if value and value.strip() else None

    def delete_secret(self, name: str) -> bool:
        """Delete a stored secret. Returns True if removed, False if absent."""
        try:
            self._backend.delete_password(SERVICE_NAME, name.strip())
        except PasswordDeleteError:
            return False
        except Exception:
            return False
        return True

    def list_configured_slots(
        self, extra_slots: list[str] | None = None
    ) -> dict[str, str]:
        """Return a mapping of vault slot name -> masked secret for stored keys."""
        slots = list(dict.fromkeys([*KNOWN_VAULT_SLOTS, *(extra_slots or [])]))
        found: dict[str, str] = {}
        for slot in slots:
            val = self.get_secret(slot)
            if val is not None:
                found[slot] = mask_secret(val)
        return found

    def resolve_provider_keys(self, spec: ProviderSpec) -> list[tuple[str, str]]:
        """Collect all deduplicated (label, secret) pairs for a provider.

        Resolution order:
        1. Windows Credential Manager slots in spec.vault_keys
        2. Process environment variables in spec.env_vars (supports comma-separated pools)
        3. Local .env file variables in spec.env_vars
        """
        resolved: list[tuple[str, str]] = []
        seen_values: set[str] = set()
        dotenv_vals = load_dotenv_map(self._dotenv_path)

        def add_candidate(label: str, raw: str | None) -> None:
            if not raw:
                return
            for idx, part in enumerate(raw.split(",")):
                secret = part.strip()
                if secret and secret not in seen_values:
                    seen_values.add(secret)
                    tag = label if idx == 0 else f"{label}#{idx + 1}"
                    resolved.append((tag, secret))

        for slot in spec.vault_keys:
            add_candidate(f"vault:{slot}", self.get_secret(slot))

        for env_name in spec.env_vars:
            add_candidate(f"env:{env_name}", os.getenv(env_name))
            add_candidate(f"dotenv:{env_name}", dotenv_vals.get(env_name))

        return resolved
