"""PulseEngine: orchestrates hybrid routing, multi-step tool loop, approvals, and sessions."""

from __future__ import annotations

import re
import time
from collections.abc import AsyncIterator
from pathlib import Path

import httpx

from pulse.config import ProvidersConfig, PulseSettings, RuntimeMode, load_persona
from pulse.core.network import NetworkMonitor
from pulse.core.router import HybridRouter
from pulse.core.schemas import (
    ChatMessage,
    ChatResponse,
    ProviderHealth,
    RouteTier,
    StreamEvent,
    ToolCallRequest,
)
from pulse.core.tier0 import Tier0Executor
from pulse.models.cooldown import CooldownRegistry
from pulse.models.providers import list_ollama_running, unload_ollama_models
from pulse.models.waterfall import WaterfallExecutor
from pulse.security.audit import AuditEntry, AuditLogger
from pulse.security.policy import PolicyEngine, load_permissions
from pulse.security.privacy import PrivacyGuard
from pulse.security.vault import SecretVault
from pulse.tools.browser import register_browser_tools
from pulse.tools.filesystem import register_filesystem_tools
from pulse.tools.messaging import register_messaging_tools
from pulse.tools.ocr import register_ocr_tools
from pulse.tools.registry import ApprovalCallback, ToolRegistry
from pulse.tools.shell import register_shell_tools
from pulse.tools.ui_automation import register_ui_tools
from pulse.tools.web_search import register_web_tools
from pulse.tools.windows_os import register_windows_tools


def build_default_registry(
    http_client: httpx.AsyncClient,
    vault: SecretVault,
    policy: PolicyEngine,
    audit: AuditLogger,
) -> ToolRegistry:
    """Create and populate the default v0.4.0 tool registry."""
    registry = ToolRegistry(policy=policy, audit=audit)
    register_web_tools(registry, http_client, vault, policy)
    register_filesystem_tools(registry, policy)
    register_windows_tools(registry, policy)
    register_shell_tools(registry, policy)
    register_ocr_tools(registry)
    register_ui_tools(registry, policy)
    register_browser_tools(registry, policy, vault)
    register_messaging_tools(registry, http_client, vault)
    return registry


_TOOL_HINT_RE = re.compile(
    r"(?i)(?:\b(?:search|web|google|fetch|browse|browser|website|site|page|url|link|news|"
    r"latest|today|current|weather|price|stock|score|who is|file|files|folder|directory|"
    r"path|read|write|save|create|edit|move|rename|delete|remove|trash|open|launch|start|"
    r"app|apps|run|execute|powershell|cmd|terminal|shell|clipboard|copy|paste|screen|ocr|"
    r"screenshot|cpu|ram|disk|battery|memory|process|processes|notepad|chrome|edge|vscode|"
    r"whatsapp|telegram|spotify|click|type|press|hotkey|window|tab|login|sign in|signin|"
    r"password|autofill|fill|send|message|msg|2025|2026|2027)\b"
    r"|https?://|~/|[a-z]:\\|\.(?:txt|md|py|pdf|docx|json|csv)\b)"
)


def _needs_tools(text: str) -> bool:
    return bool(_TOOL_HINT_RE.search(text))


class PulseEngine:
    """Core runtime brain handling routing, ReAct tool execution, and sessions."""

    def __init__(
        self,
        settings: PulseSettings,
        providers_cfg: ProvidersConfig,
        http_client: httpx.AsyncClient,
        vault: SecretVault | None = None,
        network: NetworkMonitor | None = None,
        cooldowns: CooldownRegistry | None = None,
        policy: PolicyEngine | None = None,
        audit: AuditLogger | None = None,
        registry: ToolRegistry | None = None,
        system_prompt: str | None = None,
        data_dir: Path | None = None,
    ) -> None:
        self.settings = settings
        self.providers_cfg = providers_cfg
        self.http_client = http_client
        self.vault = vault or SecretVault()
        self.network = network or NetworkMonitor(
            probe_interval_s=settings.routing.network_probe_interval_s,
            probe_timeout_s=settings.routing.network_probe_timeout_s,
        )
        self.cooldowns = cooldowns or CooldownRegistry()
        self.policy = policy or PolicyEngine(load_permissions())
        self.audit = audit or AuditLogger(data_dir=data_dir)
        self.tools = registry or build_default_registry(
            self.http_client, self.vault, self.policy, self.audit
        )
        self.system_prompt = system_prompt or load_persona()
        self.tier0 = Tier0Executor()
        self.privacy = PrivacyGuard(
            force_local_tags=settings.privacy.force_local_tags,
            redact_secrets=settings.privacy.redact_secrets_before_cloud,
        )
        self.router = HybridRouter(privacy_guard=self.privacy, tier0=self.tier0)
        self.waterfall = WaterfallExecutor(
            http_client=self.http_client,
            settings=self.settings,
            providers_cfg=self.providers_cfg,
            vault=self.vault,
            cooldowns=self.cooldowns,
            network=self.network,
        )
        self._sessions: dict[str, list[ChatMessage]] = {}

    def get_history(self, session_id: str) -> list[ChatMessage]:
        """Return recent messages for a session."""
        return list(self._sessions.get(session_id, []))

    def clear_session(self, session_id: str) -> None:
        """Clear stored turns for a session."""
        self._sessions.pop(session_id, None)

    def provider_health(self) -> list[ProviderHealth]:
        """Return safe status summary for configured providers."""
        return self.waterfall.health_snapshot()

    def recent_audit(self, limit: int = 20) -> list[AuditEntry]:
        """Return recent tool audit entries."""
        return self.audit.recent(limit=limit)

    async def unload_local_models(self) -> list[str]:
        """Unload any loaded Ollama models immediately to free system RAM."""
        return await unload_ollama_models(self.http_client, self.settings.ollama.base_url)

    async def running_local_models(self) -> list[str]:
        """Return names of currently loaded Ollama models."""
        return await list_ollama_running(self.http_client, self.settings.ollama.base_url)

    async def stream_turn(
        self,
        text: str,
        *,
        session_id: str = "default",
        channel: str = "cli",
        mode: RuntimeMode | None = None,
        approval_cb: ApprovalCallback | None = None,
        enable_tools: bool = True,
    ) -> AsyncIterator[StreamEvent]:
        """Route and execute a turn, looping over tool calls up to max_tool_steps."""
        t_start = time.perf_counter()
        active_mode = mode or self.settings.routing.default_mode
        decision = self.router.decide(
            text,
            mode=active_mode,
            is_online=self.network.is_online,
            has_cloud_keys=self.waterfall.has_ready_cloud_keys(),
        )

        if decision.tier == RouteTier.TIER0_INSTANT:
            cmd = decision.instant_command or "help"
            if cmd == "unload_local":
                unloaded = await self.unload_local_models()
                reply = (
                    f"Unloaded local model(s): {', '.join(unloaded)}"
                    if unloaded
                    else "No local Ollama models are currently loaded in RAM."
                )
            else:
                reply = self.tier0.execute_sync(cmd)

            elapsed_ms = round((time.perf_counter() - t_start) * 1000.0, 2)
            yield StreamEvent(
                type="meta",
                tier=RouteTier.TIER0_INSTANT,
                provider="local-tier0",
                model="deterministic",
                routing_ms=round(decision.routing_ms, 2),
                redactions_count=decision.redactions_count,
            )
            yield StreamEvent(type="token", delta=reply)
            yield StreamEvent(
                type="done",
                tier=RouteTier.TIER0_INSTANT,
                provider="local-tier0",
                model="deterministic",
                latency_ms=elapsed_ms,
                routing_ms=round(decision.routing_ms, 2),
                redactions_count=decision.redactions_count,
            )
            return

        history = self._sessions.setdefault(session_id, [])
        user_msg = ChatMessage(role="user", content=decision.sanitized_text)
        max_msgs = self.settings.routing.max_history_turns * 2
        window: list[ChatMessage] = [*history, user_msg][-max_msgs:]

        use_tools = enable_tools and _needs_tools(decision.sanitized_text)
        gemini_tools = self.tools.to_gemini_tools() if use_tools else None
        openai_tools = self.tools.to_openai_tools() if use_tools else None
        max_steps = self.policy.config.limits.max_tool_steps if use_tools else 1

        final_provider = "unknown"
        final_model = "unknown"
        final_tier: RouteTier = decision.tier
        meta_emitted = False
        final_assistant_chunks: list[str] = []

        for _step in range(max_steps):
            step_text: list[str] = []
            step_calls: list[ToolCallRequest] = []

            if decision.tier == RouteTier.LOCAL_OLLAMA:
                stream = self.waterfall.stream_local_ollama(
                    window, self.system_prompt, openai_tools=openai_tools
                )
            else:
                stream = self.waterfall.stream_cloud_then_fallback(
                    window,
                    self.system_prompt,
                    gemini_tools=gemini_tools,
                    openai_tools=openai_tools,
                    allow_ollama_fallback=active_mode != RuntimeMode.CLOUD,
                )

            had_error = False
            async for ev, tool_call in stream:
                if tool_call is not None:
                    step_calls.append(tool_call)
                    continue
                if ev is None:
                    continue
                if ev.type == "meta":
                    if ev.tier is not None:
                        final_tier = ev.tier
                    if ev.provider is not None:
                        final_provider = ev.provider
                    if ev.model is not None:
                        final_model = ev.model
                    if not meta_emitted:
                        meta_emitted = True
                        ev.routing_ms = round(decision.routing_ms, 2)
                        ev.redactions_count = decision.redactions_count
                        yield ev
                elif ev.type == "token":
                    step_text.append(ev.delta)
                    yield ev
                elif ev.type == "error":
                    had_error = True
                    yield ev
                    break

            if had_error:
                return

            joined = "".join(step_text).strip()
            if not step_calls:
                final_assistant_chunks.append(joined)
                break

            assistant_msg = ChatMessage(
                role="assistant", content=joined, tool_calls=step_calls
            )
            window.append(assistant_msg)

            for tc in step_calls:
                yield StreamEvent(
                    type="tool_start",
                    tool_name=tc.name,
                    tool_args=tc.arguments,
                )
                ok, output, _pol = await self.tools.execute(
                    tc.name,
                    tc.arguments,
                    session_id=session_id,
                    channel=channel,
                    approval_cb=approval_cb,
                )
                yield StreamEvent(
                    type="tool_result",
                    tool_name=tc.name,
                    tool_ok=ok,
                    delta=output[:400],
                )
                window.append(
                    ChatMessage(
                        role="tool",
                        name=tc.name,
                        tool_call_id=tc.id,
                        content=output,
                    )
                )

        final_reply = "\n".join(c for c in final_assistant_chunks if c).strip()
        if final_reply:
            history.append(user_msg)
            history.append(ChatMessage(role="assistant", content=final_reply))
            if len(history) > max_msgs:
                del history[:-max_msgs]

        yield StreamEvent(
            type="done",
            tier=final_tier,
            provider=final_provider,
            model=final_model,
            latency_ms=round((time.perf_counter() - t_start) * 1000.0, 2),
            routing_ms=round(decision.routing_ms, 2),
            redactions_count=decision.redactions_count,
        )

    async def run_turn(
        self,
        text: str,
        *,
        session_id: str = "default",
        channel: str = "http",
        mode: RuntimeMode | None = None,
        approval_cb: ApprovalCallback | None = None,
        enable_tools: bool = True,
    ) -> ChatResponse:
        """Execute one turn and return the complete aggregated ChatResponse."""
        chunks: list[str] = []
        tools_used: list[str] = []
        tier = RouteTier.TIER0_INSTANT
        provider = "unknown"
        model = "unknown"
        latency_ms = 0.0
        routing_ms = 0.0
        redactions = 0

        async for event in self.stream_turn(
            text,
            session_id=session_id,
            channel=channel,
            mode=mode,
            approval_cb=approval_cb,
            enable_tools=enable_tools,
        ):
            if event.type == "meta":
                if event.tier is not None:
                    tier = event.tier
                if event.provider is not None:
                    provider = event.provider
                if event.model is not None:
                    model = event.model
                if event.routing_ms is not None:
                    routing_ms = event.routing_ms
                redactions = event.redactions_count
            elif event.type == "tool_start" and event.tool_name:
                tools_used.append(event.tool_name)
            elif event.type == "token":
                chunks.append(event.delta)
            elif event.type == "done":
                if event.tier is not None:
                    tier = event.tier
                if event.provider is not None:
                    provider = event.provider
                if event.model is not None:
                    model = event.model
                if event.latency_ms is not None:
                    latency_ms = event.latency_ms
                if event.routing_ms is not None:
                    routing_ms = event.routing_ms
                redactions = max(redactions, event.redactions_count)
            elif event.type == "error":
                raise RuntimeError(event.error or "Unknown execution error")

        return ChatResponse(
            reply="".join(chunks),
            tier=tier,
            provider=provider,
            model=model,
            latency_ms=latency_ms,
            routing_ms=routing_ms,
            redactions_count=redactions,
            tools_used=tools_used,
        )
