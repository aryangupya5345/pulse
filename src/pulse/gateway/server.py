"""Localhost FastAPI gateway with WebSocket streaming, approvals, and audit log."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel

from pulse import __version__
from pulse.config import (
    ProvidersConfig,
    PulseSettings,
    load_providers,
    load_settings,
)
from pulse.core.agent import PulseEngine
from pulse.core.network import NetworkMonitor
from pulse.core.schemas import ChatRequest, ChatResponse, ProviderHealth, StreamEvent
from pulse.security.audit import AuditEntry
from pulse.security.policy import ActionTier


class HealthResponse(BaseModel):
    """Gateway health payload."""

    status: str
    version: str
    is_online: bool
    default_mode: str
    ollama_running_models: list[str]
    tools_count: int


class UnloadResponse(BaseModel):
    """Result of unloading local Ollama models."""

    unloaded: list[str]


def create_app(
    settings: PulseSettings | None = None,
    providers_cfg: ProvidersConfig | None = None,
    engine_override: PulseEngine | None = None,
) -> FastAPI:
    """Create the localhost-only FastAPI gateway application."""
    cfg = settings or load_settings()
    prov = providers_cfg or load_providers()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if engine_override is not None:
            app.state.engine = engine_override
            yield
            return

        client = httpx.AsyncClient(http2=True, follow_redirects=True)
        network = NetworkMonitor(
            probe_interval_s=cfg.routing.network_probe_interval_s,
            probe_timeout_s=cfg.routing.network_probe_timeout_s,
        )
        await network.start()
        app.state.engine = PulseEngine(
            settings=cfg,
            providers_cfg=prov,
            http_client=client,
            network=network,
        )
        try:
            yield
        finally:
            await network.stop()
            await client.aclose()

    app = FastAPI(title="Pulse Gateway", version=__version__, lifespan=lifespan)

    @app.get("/health", response_model=HealthResponse)
    async def health() -> HealthResponse:
        engine: PulseEngine = app.state.engine
        running = await engine.running_local_models()
        return HealthResponse(
            status="ok",
            version=__version__,
            is_online=engine.network.is_online,
            default_mode=engine.settings.routing.default_mode.value,
            ollama_running_models=running,
            tools_count=len(engine.tools.names()),
        )

    @app.get("/v1/providers", response_model=list[ProviderHealth])
    async def providers() -> list[ProviderHealth]:
        engine: PulseEngine = app.state.engine
        return engine.provider_health()

    @app.get("/v1/audit", response_model=list[AuditEntry])
    async def audit_logs(limit: int = 20) -> list[AuditEntry]:
        engine: PulseEngine = app.state.engine
        return engine.recent_audit(limit=max(1, min(limit, 200)))

    @app.post("/v1/chat", response_model=ChatResponse)
    async def chat(req: ChatRequest) -> ChatResponse:
        engine: PulseEngine = app.state.engine
        try:
            return await engine.run_turn(
                req.text, session_id=req.session_id, channel="http", mode=req.mode
            )
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @app.post("/v1/models/unload", response_model=UnloadResponse)
    async def unload_models() -> UnloadResponse:
        engine: PulseEngine = app.state.engine
        unloaded = await engine.unload_local_models()
        return UnloadResponse(unloaded=unloaded)

    @app.websocket("/v1/ws")
    async def ws_chat(websocket: WebSocket) -> None:
        await websocket.accept()
        engine: PulseEngine = app.state.engine
        pending_approvals: dict[str, asyncio.Future[bool]] = {}
        loop = asyncio.get_running_loop()

        async def ws_approval_cb(
            tool_name: str, reason: str, _tier: ActionTier, args: dict[str, Any]
        ) -> bool:
            aid = uuid.uuid4().hex[:10]
            fut: asyncio.Future[bool] = loop.create_future()
            pending_approvals[aid] = fut
            await websocket.send_json(
                StreamEvent(
                    type="approval_required",
                    tool_name=tool_name,
                    tool_args=args,
                    approval_id=aid,
                    approval_reason=reason,
                ).model_dump(mode="json")
            )
            try:
                timeout = float(engine.policy.config.limits.approval_timeout_seconds)
                return await asyncio.wait_for(fut, timeout=timeout)
            except TimeoutError:
                return False
            finally:
                pending_approvals.pop(aid, None)

        async def run_chat_request(req: ChatRequest) -> None:
            async for event in engine.stream_turn(
                req.text,
                session_id=req.session_id,
                channel="ws",
                mode=req.mode,
                approval_cb=ws_approval_cb,
            ):
                await websocket.send_json(event.model_dump(mode="json"))

        active_task: asyncio.Task[None] | None = None
        try:
            while True:
                raw = await websocket.receive_json()
                if isinstance(raw, dict) and raw.get("type") == "approval_response":
                    aid = str(raw.get("approval_id", ""))
                    fut = pending_approvals.get(aid)
                    if fut is not None and not fut.done():
                        fut.set_result(bool(raw.get("approved", False)))
                    continue

                req = ChatRequest.model_validate(raw)
                if active_task is not None and not active_task.done():
                    await websocket.send_json(
                        StreamEvent(
                            type="error", error="A turn is already running on this socket."
                        ).model_dump(mode="json")
                    )
                    continue
                active_task = asyncio.create_task(run_chat_request(req))
        except WebSocketDisconnect:
            if active_task is not None and not active_task.done():
                active_task.cancel()
            for fut in pending_approvals.values():
                if not fut.done():
                    fut.set_result(False)

    return app


app = create_app()
_ = json  # keep clean json import available if extended
