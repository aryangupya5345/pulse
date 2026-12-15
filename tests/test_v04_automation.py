"""Tests for v0.4.0 blind-vault logins, anti-phishing guard, UI/browser, and messaging."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

from pulse.security.audit import AuditLogger
from pulse.security.policy import ActionTier, PermissionsConfig, PolicyEngine
from pulse.security.vault import SecretVault
from pulse.tools.browser import domain_matches_site, format_dom_snapshot, register_browser_tools
from pulse.tools.messaging import register_messaging_tools
from pulse.tools.registry import ToolRegistry
from pulse.tools.ui_automation import format_uia_snapshot
from tests.conftest import InMemoryKeyring


def test_blind_vault_login_storage_and_masking(tmp_path: Path) -> None:
    vault = SecretVault(
        backend=InMemoryKeyring(),
        login_index_path=tmp_path / "vault_logins.json",
    )
    vault.set_login("https://github.com/login", "aryan_dev", "super_secret_pw_123")
    logins = vault.list_logins()
    assert logins == {"github.com": "aryan_dev"}
    assert "super_secret_pw_123" not in str(logins)

    creds = vault.get_login("github.com")
    assert creds == ("aryan_dev", "super_secret_pw_123")
    assert vault.delete_login("github.com") is True
    assert vault.get_login("github.com") is None


def test_anti_phishing_domain_match_guard() -> None:
    assert domain_matches_site("https://github.com/login", "github.com") is True
    assert domain_matches_site("https://gist.github.com/auth", "github.com") is True
    assert domain_matches_site("https://github.com.evil.site/login", "github.com") is False
    assert domain_matches_site("https://fake-github.com/", "github.com") is False


def test_dom_and_uia_snapshot_formatters() -> None:
    dom_txt = format_dom_snapshot(
        {
            "title": "Example",
            "url": "https://example.com",
            "elements": [{"idx": 1, "tag": "button", "type": "", "text": "Sign in"}],
            "preview": "Welcome",
        }
    )
    assert '<UNTRUSTED_WEB_DATA source="browser">' in dom_txt
    assert '[1] button: "Sign in"' in dom_txt

    uia_txt = format_uia_snapshot("Notepad", [("Edit", "Text Editor"), ("MenuItem", "File")])
    assert "Window: Notepad" in uia_txt
    assert '[1] Edit: "Text Editor"' in uia_txt


@pytest.mark.asyncio
async def test_messaging_and_login_always_require_confirmation(tmp_path: Path) -> None:
    policy = PolicyEngine(PermissionsConfig(confirm_all_system_actions=False))
    audit = AuditLogger(data_dir=tmp_path / "data")
    vault = SecretVault(backend=InMemoryKeyring(), login_index_path=tmp_path / "logins.json")
    reg = ToolRegistry(policy=policy, audit=audit)

    register_browser_tools(reg, policy, vault)
    async with httpx.AsyncClient() as client:
        register_messaging_tools(reg, client, vault)

        async def deny_cb(_n: str, _r: str, _t: ActionTier, _a: dict[str, Any]) -> bool:
            return False

        ok_msg, out_msg, dec_msg = await reg.execute(
            "send_message",
            {"platform": "telegram", "recipient": "12345", "message": "hello"},
            session_id="s1",
            channel="test",
            approval_cb=deny_cb,
        )
        assert ok_msg is False
        assert dec_msg.requires_approval is True
        assert "denied" in out_msg.lower()

        ok_login, out_login, dec_login = await reg.execute(
            "browser_fill_login",
            {"site": "github.com"},
            session_id="s1",
            channel="test",
            approval_cb=deny_cb,
        )
        assert ok_login is False
        assert dec_login.requires_approval is True
        assert "denied" in out_login.lower()
