"""Windows Credential Manager + .env secret resolution without leaking keys."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Protocol

import keyring
from keyring.errors import PasswordDeleteError

from pulse.config import ProviderKind, ProvidersConfig, ProviderSpec, find_project_root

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
        login_index_path: Path | None = None,
        cache_ttl_s: float = 120.0,
    ) -> None:
        self._backend: KeyringBackend = backend if backend is not None else keyring
        self._dotenv_path = dotenv_path
        self._login_index_path = login_index_path or (
            find_project_root() / "data" / "vault_logins.json"
        )
        self._cache_ttl_s = cache_ttl_s
        self._secret_cache: dict[str, tuple[float, str | None]] = {}
        self._dotenv_sig: tuple[str, int] | None = None
        self._dotenv_cache: dict[str, str] = {}

    def _get_dotenv_cached(self) -> dict[str, str]:
        path = self._dotenv_path or (find_project_root() / ".env")
        if not path.exists():
            self._dotenv_sig = None
            self._dotenv_cache = {}
            return {}
        sig = (str(path), path.stat().st_mtime_ns)
        if sig == self._dotenv_sig:
            return self._dotenv_cache
        self._dotenv_sig = sig
        self._dotenv_cache = load_dotenv_map(path)
        return self._dotenv_cache

    def invalidate_cache(self, name: str | None = None) -> None:
        """Clear cached vault lookups after mutations or in tests."""
        if name is None:
            self._secret_cache.clear()
        else:
            self._secret_cache.pop(name.strip(), None)

    def set_secret(self, name: str, value: str) -> None:
        """Store a non-empty secret in the OS credential vault."""
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Secret value cannot be empty.")
        key = name.strip()
        self._backend.set_password(SERVICE_NAME, key, cleaned)
        self._secret_cache[key] = (time.monotonic() + self._cache_ttl_s, cleaned)

    def get_secret(self, name: str) -> str | None:
        """Retrieve a secret from the OS credential vault (TTL-cached in memory)."""
        key = name.strip()
        now = time.monotonic()
        cached = self._secret_cache.get(key)
        if cached is not None and cached[0] > now:
            return cached[1]
        try:
            value = self._backend.get_password(SERVICE_NAME, key)
        except Exception:
            return None
        result = value.strip() if value and value.strip() else None
        self._secret_cache[key] = (now + self._cache_ttl_s, result)
        return result

    def delete_secret(self, name: str) -> bool:
        """Delete a stored secret. Returns True if removed, False if absent."""
        key = name.strip()
        try:
            self._backend.delete_password(SERVICE_NAME, key)
        except PasswordDeleteError:
            self._secret_cache[key] = (time.monotonic() + self._cache_ttl_s, None)
            return False
        except Exception:
            return False
        self._secret_cache[key] = (time.monotonic() + self._cache_ttl_s, None)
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
        dotenv_vals = self._get_dotenv_cached()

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

    def _normalize_site(self, site: str) -> str:
        return site.strip().lower().removeprefix("https://").removeprefix("http://").split("/")[0]

    def _load_login_index(self) -> list[str]:
        if not self._login_index_path.exists():
            return []
        try:
            data = json.loads(self._login_index_path.read_text(encoding="utf-8"))
            return [str(s) for s in data] if isinstance(data, list) else []
        except Exception:
            return []

    def _save_login_index(self, sites: list[str]) -> None:
        self._login_index_path.parent.mkdir(parents=True, exist_ok=True)
        self._login_index_path.write_text(
            json.dumps(sorted(set(sites)), indent=2), encoding="utf-8"
        )

    def set_login(self, site: str, username: str, password: str) -> None:
        """Store site username + password encrypted in OS Credential Manager."""
        norm = self._normalize_site(site)
        if not norm or not username.strip() or not password:
            raise ValueError("Site, username, and password must all be non-empty.")
        payload = json.dumps({"username": username.strip(), "password": password})
        self.set_secret(f"login:{norm}", payload)
        sites = self._load_login_index()
        sites.append(norm)
        self._save_login_index(sites)

    def get_login(self, site: str) -> tuple[str, str] | None:
        """Retrieve (username, password) strictly inside local Python memory."""
        norm = self._normalize_site(site)
        raw = self.get_secret(f"login:{norm}")
        if raw is None:
            return None
        try:
            data = json.loads(raw)
            return str(data["username"]), str(data["password"])
        except Exception:
            return None

    def delete_login(self, site: str) -> bool:
        """Remove saved site login from Windows Credential Manager and index."""
        norm = self._normalize_site(site)
        removed = self.delete_secret(f"login:{norm}")
        sites = [s for s in self._load_login_index() if s != norm]
        self._save_login_index(sites)
        return removed

    def list_logins(self) -> dict[str, str]:
        """List saved site logins with usernames only (never exposes passwords)."""
        out: dict[str, str] = {}
        for site in self._load_login_index():
            creds = self.get_login(site)
            if creds is not None:
                out[site] = creds[0]
        return out


def resolve_gemini_keys(vault: SecretVault, providers_cfg: ProvidersConfig) -> list[str]:
    """Return deduplicated Gemini API keys from providers_cfg or default vault/env."""
    for spec in providers_cfg.sorted_enabled():
        if spec.kind == ProviderKind.GEMINI:
            return [secret for _, secret in vault.resolve_provider_keys(spec)]
    fallback = vault.get_secret("gemini") or os.getenv("GEMINI_API_KEY")
    return [fallback] if fallback else []
