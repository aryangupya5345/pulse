"""Tool registry with JSON schema export, 4-tier policy enforcement, and audit logging."""

from __future__ import annotations

import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from pulse.security.audit import AuditEntry, AuditLogger
from pulse.security.policy import ActionTier, PolicyDecision, PolicyEngine

_DOMAIN_PATTERNS: tuple[tuple[re.Pattern[str], tuple[str, ...]], ...] = (
    (
        re.compile(
            r"(?i)\b(?:search|find|web|google|fetch|news|latest|today|weather|"
            r"price|stock|score|who is)\b|https?://"
        ),
        ("smart_search", "active_window_context", "web_search", "web_fetch"),
    ),
    (
        re.compile(
            r"(?i)\b(?:file|files|folder|directory|path|read|write|save|create|edit|move|rename|"
            r"delete|remove|trash|downloads|pdf|docx)\b|[a-z]:\\|~/|"
            r"\.(?:txt|md|py|pdf|docx|json|csv)\b"
        ),
        ("fs_list", "fs_search", "fs_read", "fs_write", "fs_move", "fs_trash"),
    ),
    (
        re.compile(
            r"(?i)\b(?:volume|sound|audio|mute|unmute|brightness|dim|bright|theme|dark|light|"
            r"wifi|wi-fi|bluetooth|lock|sleep|restart|shutdown|reboot)\b"
        ),
        ("system_control", "app_open"),
    ),
    (
        re.compile(
            r"(?i)\b(?:play|pause|resume|next|previous|skip|ad|ads|intro|recap|forward|backward|"
            r"rewind|seek|fullscreen|caption|subtitle|episode|series|movie|video|song|music|"
            r"netflix|prime|hotstar|youtube)\b"
        ),
        (
            "media_control",
            "system_control",
            "screen_click_visual",
            "browser_navigate",
            "browser_click",
            "browser_type",
        ),
    ),
    (
        re.compile(
            r"(?i)\b(?:minimize|maximize|restore|close|switch|snap|scroll|zoom|refresh|reload|"
            r"tab|escape|esc|back|photo|image|picture|undo|redo|select all|desktop|window)\b"
        ),
        ("window_action", "screen_click_visual", "screen_inspect"),
    ),
    (
        re.compile(
            r"(?i)\b(?:screen|ocr|screenshot|look|see|showing|popup|dialog|button|click|verify|"
            r"stuck|error|antigravity)\b"
        ),
        (
            "screen_inspect",
            "screen_click_visual",
            "screen_verify",
            "screen_ocr",
            "window_action",
            "ui_inspect",
            "ui_click",
        ),
    ),
    (
        re.compile(
            r"(?i)\b(?:open|launch|start|app|apps|type|press|hotkey|notepad|clipboard|copy|paste|"
            r"powershell|cmd|terminal|shell|run|execute|cpu|ram|disk|battery|memory|process)\b"
        ),
        (
            "app_open",
            "app_list",
            "sys_info",
            "clipboard_read",
            "clipboard_write",
            "ui_inspect",
            "ui_click",
            "ui_type",
            "ui_hotkey",
            "shell_run",
        ),
    ),
    (
        re.compile(
            r"(?i)\b(?:browse|browser|website|site|page|brave|chrome|edge|opera|vivaldi|"
            r"login|sign in|signin|password|autofill|fill)\b"
        ),
        (
            "browser_navigate",
            "browser_snapshot",
            "browser_click",
            "browser_type",
            "browser_fill_login",
            "browser_close",
            "app_open",
        ),
    ),
    (
        re.compile(r"(?i)\b(?:whatsapp|telegram|send|message|msg|chat)\b"),
        (
            "send_message",
            "smart_search",
            "active_window_context",
            "screen_inspect",
            "screen_verify",
            "screen_click_visual",
            "app_open",
        ),
    ),
    (
        re.compile(r"(?i)\b(?:remember|recall|forget|memory|index|rag|docs|notes)\b"),
        ("memory_remember", "memory_recall", "rag_index", "rag_search"),
    ),
)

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

    def select_for_query(self, text: str) -> list[str] | None:
        """Select a lean subset of relevant tool names to reduce prompt tokens and latency.

        Returns None when all tools should be sent (no specific domain matched).
        """
        selected: set[str] = set()
        for pat, names in _DOMAIN_PATTERNS:
            if pat.search(text):
                for name in names:
                    if name in self._tools:
                        selected.add(name)
        if not selected:
            return None
        return [name for name in self._tools if name in selected]

    def to_openai_tools(self, subset: list[str] | None = None) -> list[dict[str, Any]]:
        """Export tool declarations in OpenAI/Groq/Ollama function-calling format."""
        specs = (
            [self._tools[n] for n in subset if n in self._tools]
            if subset is not None
            else list(self._tools.values())
        )
        return [
            {
                "type": "function",
                "function": {
                    "name": spec.name,
                    "description": spec.description,
                    "parameters": spec.parameters,
                },
            }
            for spec in specs
        ]

    def to_gemini_tools(self, subset: list[str] | None = None) -> list[dict[str, Any]]:
        """Export tool declarations in Gemini functionDeclarations format."""
        specs = (
            [self._tools[n] for n in subset if n in self._tools]
            if subset is not None
            else list(self._tools.values())
        )
        declarations: list[dict[str, Any]] = []
        for spec in specs:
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
