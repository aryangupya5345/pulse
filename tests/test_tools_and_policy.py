"""Tests for 4-tier PolicyEngine, AuditLogger, SSRF guard, and tool-calling agent loop."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from pulse.config import ProvidersConfig, PulseSettings
from pulse.core.agent import PulseEngine
from pulse.core.network import NetworkMonitor
from pulse.gateway.server import create_app
from pulse.security.audit import AuditLogger
from pulse.security.policy import ActionTier, PermissionsConfig, PolicyEngine
from pulse.security.vault import SecretVault
from pulse.tools.filesystem import register_filesystem_tools
from pulse.tools.registry import ToolRegistry


def test_policy_blocks_protected_paths_ssrf_and_dangerous_shell(tmp_path: Path) -> None:
    cfg = PermissionsConfig(
        confirm_all_system_actions=False,
        workspace_dirs=[str(tmp_path / "PulseWorkspace")],
        blocked_path_patterns=[".ssh", ".env", "Login Data", "\\Windows\\System32"],
        blocked_shell_patterns=[r"Remove-Item.*-Recurse.*-Force", r"\bformat\b"],
        readonly_shell_prefixes=["Get-Date", "Get-Process"],
    )
    policy = PolicyEngine(cfg)

    d_ssh = policy.classify_path_action(r"C:\Users\aryan\.ssh\id_rsa", write=False)
    assert d_ssh.tier == ActionTier.TIER_3_BLOCKED
    assert d_ssh.allowed is False

    d_env = policy.classify_path_action(tmp_path / ".env", write=False)
    assert d_env.tier == ActionTier.TIER_3_BLOCKED

    d_ws = policy.classify_path_action(tmp_path / "PulseWorkspace" / "note.txt", write=True)
    assert d_ws.tier == ActionTier.TIER_1_WORKSPACE_WRITE
    assert d_ws.requires_approval is False

    d_ext = policy.classify_path_action(tmp_path / "outside.txt", write=True)
    assert d_ext.tier == ActionTier.TIER_2_SYSTEM_MUTATE
    assert d_ext.requires_approval is True

    d_ro = policy.classify_shell("Get-Date")
    assert d_ro.tier == ActionTier.TIER_0_READ
    assert d_ro.requires_approval is False

    d_chain = policy.classify_shell("Get-Date; Remove-Item foo")
    assert d_chain.requires_approval is True

    d_bad = policy.classify_shell("Remove-Item C:\\temp -Recurse -Force")
    assert d_bad.tier == ActionTier.TIER_3_BLOCKED
    assert d_bad.allowed is False

    assert policy.validate_external_url("http://127.0.0.1:8765/health") is not None
    assert policy.validate_external_url("http://169.254.169.254/latest") is not None
    assert policy.validate_external_url("file:///C:/Windows/win.ini") is not None
    assert policy.validate_external_url("https://example.com/article") is None


def test_confirm_all_system_actions_requires_approval_everywhere(tmp_path: Path) -> None:
    policy = PolicyEngine(
        PermissionsConfig(
            confirm_all_system_actions=True,
            workspace_dirs=[str(tmp_path / "PulseWorkspace")],
            readonly_shell_prefixes=["Get-Date"],
        )
    )
    assert policy.classify_path_action(
        tmp_path / "PulseWorkspace" / "note.txt", write=True
    ).requires_approval is True
    assert policy.classify_shell("Get-Date").requires_approval is True
    assert policy.classify_system_action("app_open").requires_approval is True
    assert policy.classify_path_action(
        tmp_path / "PulseWorkspace" / "note.txt", write=False
    ).requires_approval is False


@pytest.mark.asyncio
async def test_registry_enforces_approval_and_writes_audit(tmp_path: Path) -> None:
    cfg = PermissionsConfig(
        confirm_all_system_actions=False,
        workspace_dirs=[str(tmp_path / "ws")],
        blocked_path_patterns=[".env"],
    )
    policy = PolicyEngine(cfg)
    audit = AuditLogger(data_dir=tmp_path / "data")
    reg = ToolRegistry(policy=policy, audit=audit)
    register_filesystem_tools(reg, policy)

    ws_file = tmp_path / "ws" / "hello.txt"
    ok, _out, dec = await reg.execute(
        "fs_write",
        {"path": str(ws_file), "content": "hi pulse"},
        session_id="s1",
        channel="test",
    )
    assert ok is True
    assert dec.tier == ActionTier.TIER_1_WORKSPACE_WRITE
    assert ws_file.read_text(encoding="utf-8") == "hi pulse"

    outside = tmp_path / "outside.txt"
    async def deny_cb(_n: str, _r: str, _t: ActionTier, _a: dict[str, Any]) -> bool:
        return False

    ok_denied, msg_denied, _ = await reg.execute(
        "fs_write",
        {"path": str(outside), "content": "nope"},
        session_id="s1",
        channel="test",
        approval_cb=deny_cb,
    )
    assert ok_denied is False
    assert "denied" in msg_denied.lower()
    assert not outside.exists()

    entries = audit.recent(limit=5)
    assert len(entries) == 2
    assert entries[0].decision == "denied"
    assert entries[1].decision == "auto"


@pytest.mark.asyncio
async def test_gemini_multi_step_tool_loop_and_ws_approval(
    tmp_path: Path,
    sample_settings: PulseSettings,
    sample_providers: ProvidersConfig,
    fake_vault: SecretVault,
) -> None:
    fake_vault.set_secret("gemini", "gem-key")
    ws_dir = tmp_path / "ws"
    outside_file = tmp_path / "approved_note.txt"
    call_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        if "generativelanguage.googleapis.com" in str(request.url):
            call_count += 1
            if call_count == 1:
                fc_payload = json.dumps(
                    {
                        "name": "fs_write",
                        "args": {"path": str(outside_file), "content": "done!"},
                    }
                )
                sse = (
                    'data: {"candidates":[{"content":{"parts":[{"functionCall":'
                    + fc_payload
                    + '}]}}]}\n\n'
                )
                return httpx.Response(200, text=sse)
            sse2 = 'data: {"candidates":[{"content":{"parts":[{"text":"Saved your note."}]}}]}\n\n'
            return httpx.Response(200, text=sse2)
        return httpx.Response(404)

    policy = PolicyEngine(
        PermissionsConfig(confirm_all_system_actions=False, workspace_dirs=[str(ws_dir)])
    )
    audit = AuditLogger(data_dir=tmp_path / "data")
    reg = ToolRegistry(policy=policy, audit=audit)
    register_filesystem_tools(reg, policy)

    async def always_online(_: float) -> bool:
        return True

    engine = PulseEngine(
        settings=sample_settings,
        providers_cfg=sample_providers,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        vault=fake_vault,
        network=NetworkMonitor(probe_fn=always_online),
        policy=policy,
        audit=audit,
        registry=reg,
    )
    app = create_app(
        settings=sample_settings,
        providers_cfg=sample_providers,
        engine_override=engine,
    )

    with TestClient(app) as client, client.websocket_connect("/v1/ws") as ws:
        ws.send_json({"text": "save a note outside workspace", "session_id": "s_ws"})
        frames: list[dict[str, Any]] = []
        while True:
            msg = ws.receive_json()
            frames.append(msg)
            if msg["type"] == "approval_required":
                ws.send_json(
                    {
                        "type": "approval_response",
                        "approval_id": msg["approval_id"],
                        "approved": True,
                    }
                )
            if msg["type"] == "done":
                break

        assert outside_file.read_text(encoding="utf-8") == "done!"
        assert any(f["type"] == "token" and f["delta"] == "Saved your note." for f in frames)
        assert client.get("/v1/audit").status_code == 200
