"""Tests for SecretVault isolation and PrivacyGuard redaction."""

from __future__ import annotations

from pathlib import Path

import pytest

from pulse.config import ProviderKind, ProviderSpec
from pulse.security.privacy import PrivacyGuard
from pulse.security.vault import SecretVault, mask_secret
from tests.conftest import InMemoryKeyring


def test_mask_secret_never_exposes_prefix() -> None:
    assert mask_secret("AIzaSyDUMMYTESTKEY1234567890") == "***7890"
    assert mask_secret("abc") == "****"


def test_vault_resolves_keyring_env_and_dotenv_dedup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dotenv = tmp_path / ".env"
    dotenv.write_text("GEMINI_API_KEY=key_from_dotenv,key_from_vault\n", encoding="utf-8")

    keyring_backend = InMemoryKeyring()
    vault = SecretVault(backend=keyring_backend, dotenv_path=dotenv)
    vault.set_secret("gemini", "key_from_vault")
    monkeypatch.setenv("GEMINI_API_KEY", "key_from_env")

    spec = ProviderSpec(
        name="gemini",
        kind=ProviderKind.GEMINI,
        base_url="https://example.invalid",
        model="gemini-2.5-flash",
        vault_keys=["gemini"],
        env_vars=["GEMINI_API_KEY"],
    )
    resolved = vault.resolve_provider_keys(spec)
    secrets = [val for _, val in resolved]
    assert secrets == ["key_from_vault", "key_from_env", "key_from_dotenv"]


def test_vault_set_list_delete(fake_vault: SecretVault) -> None:
    fake_vault.set_secret("gemini", "secret_val_9999")
    listed = fake_vault.list_configured_slots()
    assert listed["gemini"] == "***9999"
    assert fake_vault.delete_secret("gemini") is True
    assert fake_vault.delete_secret("gemini") is False
    assert fake_vault.get_secret("gemini") is None


def test_privacy_guard_forces_local_and_redacts_secrets() -> None:
    guard = PrivacyGuard()
    res = guard.inspect("#local summarize my notes with AIzaSyDUMMYKEY12345678901234567890123")
    assert res.force_local is True
    assert res.redactions_count == 1
    assert "[REDACTED_SECRET]" in res.sanitized_text
    assert "#local" not in res.sanitized_text

    path_res = guard.inspect(r"read C:\Users\aryan\.ssh\id_rsa please")
    assert path_res.force_local is True
    assert "sensitive_path" in path_res.reasons
