"""4-tier action permission policy, path jail, SSRF guard, and shell classifier."""

from __future__ import annotations

import ipaddress
import re
from enum import StrEnum
from pathlib import Path
from urllib.parse import urlparse

import yaml
from pydantic import BaseModel, Field

from pulse.config import find_project_root


class ActionTier(StrEnum):
    """Security classification governing execution approval."""

    TIER_0_READ = "tier_0_read"
    TIER_1_WORKSPACE_WRITE = "tier_1_workspace_write"
    TIER_2_SYSTEM_MUTATE = "tier_2_system_mutate"
    TIER_3_BLOCKED = "tier_3_blocked"


class PolicyLimits(BaseModel):
    """Runtime guardrails for tool steps, timeouts, and truncation."""

    max_tool_steps: int = 8
    shell_timeout_seconds: int = 20
    max_output_chars: int = 12000
    approval_timeout_seconds: int = 60


class PermissionsConfig(BaseModel):
    """Loaded permissions.yaml schema."""

    confirm_all_system_actions: bool = False
    blocked_capture_titles: list[str] = Field(
        default_factory=lambda: [
            "credential manager",
            "windows security",
            "bitwarden",
            "1password",
            "keepass",
            "lastpass",
            "enter password",
        ]
    )
    workspace_dirs: list[str] = Field(default_factory=lambda: ["~/Documents/PulseWorkspace"])
    blocked_path_patterns: list[str] = Field(default_factory=list)
    blocked_shell_patterns: list[str] = Field(default_factory=list)
    readonly_shell_prefixes: list[str] = Field(default_factory=list)
    limits: PolicyLimits = Field(default_factory=PolicyLimits)


def load_permissions(root: Path | None = None) -> PermissionsConfig:
    """Load config/permissions.yaml or return safe defaults."""
    base = find_project_root(root)
    path = base / "config" / "permissions.yaml"
    if not path.exists():
        return PermissionsConfig()
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return PermissionsConfig.model_validate(raw)


class PolicyDecision(BaseModel):
    """Outcome of classifying a requested tool action."""

    tier: ActionTier
    allowed: bool
    requires_approval: bool
    reason: str


class PolicyEngine:
    """Enforces path protection, shell classification, and SSRF URL safety."""

    def __init__(self, config: PermissionsConfig | None = None) -> None:
        self.config = config or load_permissions()
        self._workspaces = [
            Path(p).expanduser().resolve() for p in self.config.workspace_dirs
        ]
        self._blocked_shell_res = [
            re.compile(pat, re.IGNORECASE) for pat in self.config.blocked_shell_patterns
        ]
        self._readonly_prefixes = tuple(
            p.lower() for p in self.config.readonly_shell_prefixes
        )

    def ensure_workspaces_exist(self) -> None:
        """Create default workspace directories if missing."""
        for ws in self._workspaces:
            ws.mkdir(parents=True, exist_ok=True)

    def is_blocked_path(self, target: str | Path) -> str | None:
        """Return matching block reason if path touches a protected location."""
        raw_str = str(target)
        try:
            resolved_str = str(Path(target).expanduser().resolve())
        except Exception:
            resolved_str = raw_str

        candidates = (raw_str.lower(), resolved_str.lower())
        for pattern in self.config.blocked_path_patterns:
            pat_low = pattern.lower()
            for candidate in candidates:
                if pat_low == ".env":
                    if re.search(r"(?:^|[\\/])\.env(?:\.|$)", candidate):
                        return f"Protected secret path pattern: {pattern}"
                elif pat_low in candidate:
                    return f"Protected path pattern: {pattern}"
        return None

    def is_in_workspace(self, target: str | Path) -> bool:
        """Return True if target resolves inside an approved writable workspace."""
        try:
            resolved = Path(target).expanduser().resolve()
        except Exception:
            return False
        return any(resolved == ws or ws in resolved.parents for ws in self._workspaces)

    def classify_path_action(
        self, target: str | Path, *, write: bool = False, delete: bool = False
    ) -> PolicyDecision:
        """Classify a filesystem read, write, move, or Recycle-Bin delete."""
        blocked = self.is_blocked_path(target)
        if blocked is not None:
            return PolicyDecision(
                tier=ActionTier.TIER_3_BLOCKED,
                allowed=False,
                requires_approval=False,
                reason=blocked,
            )

        if not write and not delete:
            return PolicyDecision(
                tier=ActionTier.TIER_0_READ,
                allowed=True,
                requires_approval=False,
                reason="read-only filesystem operation",
            )

        if not delete and self.is_in_workspace(target):
            return PolicyDecision(
                tier=ActionTier.TIER_1_WORKSPACE_WRITE,
                allowed=True,
                requires_approval=self.config.confirm_all_system_actions,
                reason="write inside PulseWorkspace",
            )

        action_name = "trash" if delete else "outside-workspace write"
        return PolicyDecision(
            tier=ActionTier.TIER_2_SYSTEM_MUTATE,
            allowed=True,
            requires_approval=True,
            reason=f"{action_name} requires explicit confirmation",
        )

    def classify_shell(self, command: str) -> PolicyDecision:
        """Classify a PowerShell command into blocked, read-only, or mutating."""
        cleaned = command.strip()
        if not cleaned:
            return PolicyDecision(
                tier=ActionTier.TIER_3_BLOCKED,
                allowed=False,
                requires_approval=False,
                reason="Empty shell command",
            )

        for pat in self._blocked_shell_res:
            if pat.search(cleaned):
                return PolicyDecision(
                    tier=ActionTier.TIER_3_BLOCKED,
                    allowed=False,
                    requires_approval=False,
                    reason=f"Command matches blocked safety rule: {pat.pattern}",
                )

        # Chained commands with ; | & > always require approval even if prefixed safely.
        has_chaining = any(ch in cleaned for ch in (";", "|", "&", ">", "`n"))
        lowered = cleaned.lower()
        if not has_chaining and any(lowered.startswith(pfx) for pfx in self._readonly_prefixes):
            return PolicyDecision(
                tier=ActionTier.TIER_0_READ,
                allowed=True,
                requires_approval=self.config.confirm_all_system_actions,
                reason="allowlisted read-only shell command",
            )

        return PolicyDecision(
            tier=ActionTier.TIER_2_SYSTEM_MUTATE,
            allowed=True,
            requires_approval=True,
            reason="shell execution requires confirmation",
        )

    def classify_system_action(self, reason: str) -> PolicyDecision:
        """Classify desktop actions like app_open or clipboard_write."""
        return PolicyDecision(
            tier=ActionTier.TIER_1_WORKSPACE_WRITE,
            allowed=True,
            requires_approval=self.config.confirm_all_system_actions,
            reason=reason,
        )

    def validate_external_url(self, url: str) -> str | None:
        """Validate web URL and block SSRF targets (localhost, private/link-local IPs).

        Returns an error string if blocked, else None.
        """
        try:
            parsed = urlparse(url.strip())
        except Exception:
            return "Malformed URL"

        if parsed.scheme not in ("http", "https"):
            return f"Unsupported URL scheme '{parsed.scheme}'; only http/https allowed"

        host = (parsed.hostname or "").strip().lower()
        if not host:
            return "URL missing hostname"
        if host in {"localhost", "127.0.0.1", "0.0.0.0", "::1"} or host.endswith(".local"):
            return f"Blocked local/internal host: {host}"

        try:
            ip_obj = ipaddress.ip_address(host)
            if (
                ip_obj.is_private
                or ip_obj.is_loopback
                or ip_obj.is_link_local
                or ip_obj.is_reserved
                or ip_obj.is_multicast
            ):
                return f"Blocked non-public IP address: {host}"
        except ValueError:
            pass

        return None
