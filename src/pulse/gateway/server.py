"""Localhost FastAPI gateway keeping HTTP/2 pools and network state warm."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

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
from pulse.core.schemas import ChatRequest, ChatResponse, ProviderHealth


class HealthResponse(BaseModel):
    """Gateway health payload."""

    status: str
    version: str
    is_online: bool
    default_mode: str
    ollama_running_models: list[str]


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
        )

    @app.get("/v1/providers", response_model=list[ProviderHealth])
    async def providers() -> list[ProviderHealth]:
        engine: PulseEngine = app.state.engine
        return engine.provider_health()

    @app.post("/v1/chat", response_model=ChatResponse)
    async def chat(req: ChatRequest) -> ChatResponse:
        engine: PulseEngine = app.state.engine
        try:
            return await engine.run_turn(
                req.text, session_id=req.session_id, mode=req.mode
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
        try:
            while True:
                raw = await websocket.receive_json()
                req = ChatRequest.model_validate(raw)
                async for event in engine.stream_turn(
                    req.text, session_id=req.session_id, mode=req.mode
                ):
                    await websocket.send_json(event.model_dump(mode="json"))
        except WebSocketDisconnect:
            return

    return app


app = create_app()
