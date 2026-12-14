"""Tool registry with JSON schema export, 4-tier policy enforcement, and audit logging."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from pulse.security.audit import AuditEntry, AuditLogger
from pulse.security.policy import ActionTier, PolicyDecision, PolicyEngine

ApprovalCallback = Callable[[str, str, ActionTier, dict[str, Any]], Awaitable[bool]]
ToolHandler = Callable[[dict[str, Any]], Awaitable[str]]
PolicyClassifier = Callable[[dict[str, Any]], PolicyDecision]


@dataclass(slots=True)
class ToolSpec:
    """Registered tool definition with dynamic permission classification."""

    name: str
    description: str
    parameters: dict[str, Any]
    handler: ToolHandler
    classifier: PolicyClassifier


class ToolRegistry:
    """Central registry gating all tool calls through PolicyEngine and AuditLogger."""

    def __init__(
        self,
        policy: PolicyEngine,
        audit: AuditLogger,
    ) -> None:
        self.policy = policy
        self.audit = audit
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        """Register a tool specification."""
        self._tools[spec.name] = spec

    def names(self) -> list[str]:
        """Return registered tool names in insertion order."""
        return list(self._tools.keys())

    def get(self, name: str) -> ToolSpec | None:
        """Look up a tool by name."""
        return self._tools.get(name)

    def to_openai_tools(self) -> list[dict[str, Any]]:
        """Export tool declarations in OpenAI/Groq/Ollama function-calling format."""
        return [
            {
                "type": "function",
                "function": {
                    "name": spec.name,
                    "description": spec.description,
                    "parameters": spec.parameters,
                },
            }
            for spec in self._tools.values()
        ]

    def to_gemini_tools(self) -> list[dict[str, Any]]:
        """Export tool declarations in Gemini functionDeclarations format."""
        declarations: list[dict[str, Any]] = []
        for spec in self._tools.values():
            decl: dict[str, Any] = {
                "name": spec.name,
                "description": spec.description,
            }
            if spec.parameters.get("properties"):
                decl["parameters"] = spec.parameters
            declarations.append(decl)
        return [{"functionDeclarations": declarations}]

    async def execute(
        self,
        name: str,
        args: dict[str, Any],
        *,
        session_id: str,
        channel: str,
        approval_cb: ApprovalCallback | None = None,
    ) -> tuple[bool, str, PolicyDecision]:
        """Validate, optionally request approval, execute, and audit-log one tool call."""
        t0 = time.perf_counter()
        spec = self._tools.get(name)
        args_summary = self.audit.sanitize_args(args)

        if spec is None:
            decision = PolicyDecision(
                tier=ActionTier.TIER_3_BLOCKED,
                allowed=False,
                requires_approval=False,
                reason=f"Unknown tool: {name}",
            )
            self._log(
                session_id,
                channel,
                name,
                decision,
                "blocked",
                args_summary,
                False,
                t0,
                decision.reason,
            )
            return False, f"Error: unknown tool '{name}'.", decision

        try:
            decision = spec.classifier(args)
        except Exception as exc:
            decision = PolicyDecision(
                tier=ActionTier.TIER_3_BLOCKED,
                allowed=False,
                requires_approval=False,
                reason=f"Invalid tool arguments: {exc}",
            )
            self._log(
                session_id,
                channel,
                name,
                decision,
                "blocked",
                args_summary,
                False,
                t0,
                str(exc),
            )
            return False, f"Invalid arguments for '{name}': {exc}", decision

        if not decision.allowed or decision.tier == ActionTier.TIER_3_BLOCKED:
            self._log(
                session_id,
                channel,
                name,
                decision,
                "blocked",
                args_summary,
                False,
                t0,
                decision.reason,
            )
            return False, f"Blocked by security policy: {decision.reason}", decision

        decision_label = "auto"
        if decision.requires_approval:
            if approval_cb is None:
                self._log(
                    session_id,
                    channel,
                    name,
                    decision,
                    "denied",
                    args_summary,
                    False,
                    t0,
                    "No interactive approval channel available",
                )
                return (
                    False,
                    f"Action '{name}' requires user confirmation ({decision.reason}), "
                    "but no interactive approval prompt is attached.",
                    decision,
                )
            approved = await approval_cb(name, decision.reason, decision.tier, args)
            if not approved:
                self._log(
                    session_id,
                    channel,
                    name,
                    decision,
                    "denied",
                    args_summary,
                    False,
                    t0,
                    "User denied",
                )
                return False, f"User denied execution of '{name}'.", decision
            decision_label = "approved"

        try:
            output = await spec.handler(args)
            max_chars = self.policy.config.limits.max_output_chars
            if len(output) > max_chars:
                output = output[:max_chars] + f"\n...[truncated at {max_chars} chars]"
            self._log(
                session_id,
                channel,
                name,
                decision,
                decision_label,
                args_summary,
                True,
                t0,
                None,
            )
            return True, output, decision
        except Exception as exc:
            self._log(
                session_id,
                channel,
                name,
                decision,
                decision_label,
                args_summary,
                False,
                t0,
                str(exc),
            )
            return False, f"Tool '{name}' failed: {exc}", decision

    def _log(
        self,
        session_id: str,
        channel: str,
        tool_name: str,
        decision: PolicyDecision,
        decision_label: str,
        args_summary: str,
        ok: bool,
        t0: float,
        error: str | None,
    ) -> None:
        self.audit.record(
            AuditEntry(
                session_id=session_id,
                channel=channel,
                tool_name=tool_name,
                tier=decision.tier.value,
                decision=decision_label,
                args_summary=args_summary,
                ok=ok,
                duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                error=error,
            )
        )
