"""Typer + Rich CLI channel for Pulse v0.2.0 with tool trace & approval prompts."""

from __future__ import annotations

import asyncio
import json
import socket
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any

import httpx
import psutil
import typer
import uvicorn
import websockets
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from pulse import __version__
from pulse.config import RuntimeMode, find_project_root, load_providers, load_settings
from pulse.core.agent import PulseEngine
from pulse.core.schemas import StreamEvent
from pulse.core.tier0 import format_system_stats
from pulse.models.providers import list_ollama_running, unload_ollama_models
from pulse.security.audit import AuditLogger
from pulse.security.policy import ActionTier
from pulse.security.vault import KNOWN_VAULT_SLOTS, SecretVault

app = typer.Typer(
    name="pulse",
    help="Pulse — Flash-fast local-first hybrid AI PC agent.",
    no_args_is_help=True,
)
vault_app = typer.Typer(help="Manage API keys securely in Windows Credential Manager.")
app.add_typer(vault_app, name="vault")

console = Console()


@asynccontextmanager
async def _inprocess_engine(mode_override: RuntimeMode | None = None) -> AsyncIterator[PulseEngine]:
    settings = load_settings()
    if mode_override is not None:
        settings.routing.default_mode = mode_override
    providers = load_providers()
    async with httpx.AsyncClient(http2=True, follow_redirects=True) as client:
        yield PulseEngine(settings=settings, providers_cfg=providers, http_client=client)


async def _cli_approval_cb(
    tool_name: str, reason: str, tier: ActionTier, args: dict[str, Any]
) -> bool:
    summary = json.dumps(args, ensure_ascii=False)
    if len(summary) > 300:
        summary = summary[:300] + "..."
    console.print(
        Panel(
            f"[bold yellow]Tool:[/bold yellow] {tool_name} ({tier.value})\n"
            f"[bold yellow]Reason:[/bold yellow] {reason}\n"
            f"[bold yellow]Args:[/bold yellow] {summary}",
            title="Approval Required",
            border_style="yellow",
        )
    )
    return await asyncio.to_thread(typer.confirm, "Allow this action?", False)


def _format_badge(event: StreamEvent, meta_seen: StreamEvent | None = None) -> str:
    tier = event.tier or (meta_seen.tier if meta_seen else None)
    tier_label = tier.value if tier else "done"
    prov = event.provider or (meta_seen.provider if meta_seen else "unknown")
    model = event.model or (meta_seen.model if meta_seen else "")
    model_part = f"/{model}" if model else ""
    ms = f" | {event.latency_ms:.0f}ms" if event.latency_ms is not None else ""
    route = f" (route {event.routing_ms:.1f}ms)" if event.routing_ms is not None else ""
    red = f" | redacted:{event.redactions_count}" if event.redactions_count else ""
    return f"[{tier_label} | {prov}{model_part}{ms}{route}{red}]"


def _render_stream_event(
    ev: StreamEvent, meta_seen: StreamEvent | None
) -> tuple[StreamEvent | None, bool]:
    """Render one StreamEvent frame; returns updated meta and whether an error occurred."""
    if ev.type == "meta":
        return ev, False
    if ev.type == "token":
        console.print(ev.delta, end="", highlight=False, markup=False)
        return meta_seen, False
    if ev.type == "tool_start":
        args_str = json.dumps(ev.tool_args or {}, ensure_ascii=False)[:120]
        console.print(f"\n[tool -> {ev.tool_name}({args_str})]", style="dim yellow", markup=False)
        return meta_seen, False
    if ev.type == "tool_result":
        status_txt = "ok" if ev.tool_ok else "failed"
        console.print(f"[tool <- {ev.tool_name}: {status_txt}]", style="dim green", markup=False)
        return meta_seen, False
    if ev.type == "done":
        console.print()
        console.print(_format_badge(ev, meta_seen), style="dim cyan", markup=False)
        return meta_seen, False
    if ev.type == "error":
        console.print(f"\n[red]Error:[/red] {ev.error}", markup=True)
        return meta_seen, True
    return meta_seen, False


def _gateway_port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.04):
            return True
    except OSError:
        return False


async def _try_gateway_stream(
    text: str, session_id: str, mode: RuntimeMode | None
) -> bool:
    settings = load_settings()
    if not _gateway_port_open(settings.gateway.host, settings.gateway.port):
        return False
    ws_url = f"ws://{settings.gateway.host}:{settings.gateway.port}/v1/ws"
    try:
        async with websockets.connect(ws_url, open_timeout=0.35) as ws:
            payload = {
                "text": text,
                "session_id": session_id,
                "mode": mode.value if mode else None,
            }
            await ws.send(json.dumps(payload))
            meta_seen: StreamEvent | None = None
            while True:
                raw = await ws.recv()
                raw_text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
                ev = StreamEvent.model_validate_json(raw_text)
                if ev.type == "approval_required":
                    approved = await _cli_approval_cb(
                        ev.tool_name or "unknown",
                        ev.approval_reason or "confirmation required",
                        ActionTier.TIER_2_SYSTEM_MUTATE,
                        ev.tool_args or {},
                    )
                    await ws.send(
                        json.dumps(
                            {
                                "type": "approval_response",
                                "approval_id": ev.approval_id,
                                "approved": approved,
                            }
                        )
                    )
                    continue
                meta_seen, had_error = _render_stream_event(ev, meta_seen)
                if ev.type == "done" or had_error:
                    return True
    except Exception:
        return False


async def _run_ask(prompt_text: str, mode: RuntimeMode | None, session_id: str) -> None:
    if await _try_gateway_stream(prompt_text, session_id, mode):
        return

    async with _inprocess_engine(mode) as engine:
        meta_seen: StreamEvent | None = None
        async for ev in engine.stream_turn(
            prompt_text,
            session_id=session_id,
            channel="cli",
            mode=mode,
            approval_cb=_cli_approval_cb,
        ):
            meta_seen, had_error = _render_stream_event(ev, meta_seen)
            if had_error:
                raise typer.Exit(code=1)


@app.command()
def ask(
    prompt: Annotated[list[str], typer.Argument(help="Question or command for Pulse.")],
    mode: Annotated[
        RuntimeMode | None,
        typer.Option("--mode", "-m", help="Override routing mode (auto, local, cloud)."),
    ] = None,
    session: Annotated[str, typer.Option("--session", "-s", help="Session ID.")] = "cli",
) -> None:
    """Ask Pulse a single question or run an instant/tool-assisted task."""
    text = " ".join(prompt).strip()
    if not text:
        raise typer.BadParameter("Prompt cannot be empty.")
    asyncio.run(_run_ask(text, mode, session))


async def _run_chat_repl(initial_mode: RuntimeMode | None) -> None:
    async with _inprocess_engine(initial_mode) as engine:
        active_mode = initial_mode or engine.settings.routing.default_mode
        online_str = "online" if engine.network.is_online else "offline"
        console.print(
            Panel.fit(
                f"[bold cyan]Pulse v{__version__}[/bold cyan] • "
                f"mode=[yellow]{active_mode.value}[/yellow] • "
                f"network=[green]{online_str}[/green] • "
                f"tools=[cyan]{len(engine.tools.names())}[/cyan]\n"
                "Type a prompt, `#local <msg>` for private offline mode, or `/help` for commands.",
                title="Pulse Interactive Chat",
            )
        )

        while True:
            try:
                user_input = console.input("[bold green]you>[/bold green] ").strip()
            except (EOFError, KeyboardInterrupt):
                console.print("\nBye!")
                break

            if not user_input:
                continue

            lower = user_input.lower()
            if lower in {"/exit", "/quit", "exit", "quit"}:
                console.print("Bye!")
                break
            if lower == "/clear":
                engine.clear_session("repl")
                console.print("[dim]Session cleared.[/dim]")
                continue
            if lower in {"/auto", "/local", "/cloud"}:
                active_mode = RuntimeMode(lower[1:])
                console.print(f"[yellow]Mode switched to {active_mode.value}[/yellow]")
                continue
            if lower == "/providers":
                _print_providers_table(engine)
                continue
            if lower == "/status":
                console.print(format_system_stats())
                continue

            meta_seen: StreamEvent | None = None
            async for ev in engine.stream_turn(
                user_input,
                session_id="repl",
                channel="cli",
                mode=active_mode,
                approval_cb=_cli_approval_cb,
            ):
                meta_seen, _ = _render_stream_event(ev, meta_seen)


def _print_providers_table(engine: PulseEngine) -> None:
    table = Table(title="Pulse Provider Pool")
    table.add_column("Provider", style="cyan")
    table.add_column("Kind")
    table.add_column("Model")
    table.add_column("Keys")
    table.add_column("State")
    for item in engine.provider_health():
        state = (
            f"[yellow]cooldown ({item.cooldown_remaining_s}s)[/yellow]"
            if item.in_cooldown
            else ("[green]ready[/green]" if item.keys_configured > 0 else "[dim]no key[/dim]")
        )
        table.add_row(
            item.name,
            item.kind.value,
            item.model,
            str(item.keys_configured),
            state,
        )
    console.print(table)


@app.command()
def chat(
    mode: Annotated[
        RuntimeMode | None,
        typer.Option("--mode", "-m", help="Initial routing mode (auto, local, cloud)."),
    ] = None,
) -> None:
    """Start an interactive streaming chat session with Pulse."""
    asyncio.run(_run_chat_repl(mode))


@app.command()
def voice(
    hands_free: Annotated[
        bool,
        typer.Option(
            "--hands-free",
            "-h",
            help="Stay listening continuously until you say 'bye'.",
        ),
    ] = False,
    wake: Annotated[
        bool,
        typer.Option(
            "--wake",
            "-w",
            help="Require 'Hey Pulse' or 'Pulse' wake phrase in hands-free mode.",
        ),
    ] = False,
    mode: Annotated[
        RuntimeMode | None,
        typer.Option("--mode", "-m", help="Override routing mode (auto, local, cloud)."),
    ] = None,
) -> None:
    """Talk to Pulse hands-free using Indian-accent optimized voice I/O."""
    from pulse.channels.voice_channel import VoiceChannel

    async def _run() -> None:
        async with _inprocess_engine(mode) as engine:
            vc = VoiceChannel(engine, console=console)
            if hands_free:
                await vc.run_hands_free(mode=mode, require_wake=wake)
            else:
                await vc.run_once(mode=mode, require_wake=False)

    try:
        asyncio.run(_run())
    except KeyboardInterrupt:
        console.print("\n[dim]Voice stopped.[/dim]")


@app.command("audio-devices")
def audio_devices() -> None:
    """List Windows audio input/output devices with IDs and sample rates."""
    import sounddevice as sd

    table = Table(title="Pulse Audio Devices")
    table.add_column("ID", style="cyan")
    table.add_column("Name")
    table.add_column("In")
    table.add_column("Out")
    table.add_column("Rate")
    default_in, default_out = sd.default.device
    for idx, dev in enumerate(sd.query_devices()):
        marker = ""
        if idx == default_in:
            marker += " [green](default in)[/green]"
        if idx == default_out:
            marker += " [cyan](default out)[/cyan]"
        table.add_row(
            str(idx),
            f"{dev['name']}{marker}",
            str(dev["max_input_channels"]),
            str(dev["max_output_channels"]),
            str(int(dev["default_samplerate"])),
        )
    console.print(table)


@app.command("audio-test")
def audio_test(
    speak: Annotated[bool, typer.Option(help="Also test Indian-accent STT & TTS live.")] = True,
    device: Annotated[int | None, typer.Option("--device", "-d", help="Input device ID.")] = None,
    seconds: Annotated[float, typer.Option("--seconds", "-s", help="Capture duration.")] = 4.0,
) -> None:
    """Record a 4s live mic level bar, diagnose muted mic, and test Indian-accent STT/TTS."""
    import sounddevice as sd

    from pulse.voice.audio import play_chime, record_fixed_window_sync
    from pulse.voice.stt import IndianAccentSTT
    from pulse.voice.tts import IndianAccentTTS

    console.print(f"Default audio devices: [cyan]{sd.default.device}[/cyan]")
    play_chime(880.0, 0.08)

    async def _test() -> None:
        async with _inprocess_engine() as engine:
            dev = device if device is not None else engine.settings.voice.input_device
            tts = IndianAccentTTS(engine.settings.voice)
            await tts.speak("Pulse audio check. Speak for four seconds now.", allow_barge_in=False)
            console.print("[cyan]Recording live mic levels...[/cyan]")

            def show_level(rms: float) -> None:
                bars = min(20, int(rms * 400))
                console.print(f"\rMic [{'|' * bars}{' ' * (20 - bars)}] {rms:.5f}", end="")

            wav, peak, dev_rate = await asyncio.to_thread(
                record_fixed_window_sync,
                seconds,
                device=dev,
                target_rate=engine.settings.voice.sample_rate,
                on_level=show_level,
            )
            console.print(
                f"\n[green]Done[/green] (dev_rate={dev_rate}Hz, peak_rms={peak:.5f})"
            )
            if peak <= 0.00005:
                console.print(
                    "[bold red]Mic signal is completely flat![/bold red] "
                    "Check your Lenovo F4 mic-mute key, Windows Sound -> Input volume, "
                    "or try another ID from `pulse audio-devices`."
                )
                return

            if speak:
                stt = IndianAccentSTT(
                    http_client=engine.http_client,
                    vault=engine.vault,
                    voice_cfg=engine.settings.voice,
                    providers_cfg=engine.providers_cfg,
                )
                res = await stt.transcribe(wav)
                console.print(
                    f"Heard ([cyan]{res.provider}[/cyan], {res.latency_ms:.0f}ms): {res.text}"
                )
                if res.text:
                    await tts.speak(f"I heard: {res.text}", allow_barge_in=False)

    asyncio.run(_test())


@app.command()
def desktop() -> None:
    """Launch Pulse System Tray + Global Hotkeys (Alt+Space bar, Ctrl+Shift+Space voice)."""
    from pulse.channels.tray import PulseDesktopApp

    console.print(
        "[cyan]Pulse Desktop starting...[/cyan] "
        "(Alt+Space = Command Bar, Ctrl+Shift+Space = Voice, Ctrl+Shift+X = Stop)"
    )
    PulseDesktopApp().run()


@app.command()
def telegram() -> None:
    """Start outbound long-polling Telegram bot for mobile remote control."""
    import os

    from pulse.channels.telegram_channel import TelegramBotChannel

    vault = SecretVault()
    token = vault.get_secret("telegram") or os.getenv("TELEGRAM_BOT_TOKEN")
    if not token:
        console.print(
            "[red]Telegram token not set.[/red] Run: [cyan]pulse vault set telegram[/cyan]"
        )
        raise typer.Exit(code=1)

    async def _run() -> None:
        async with _inprocess_engine() as engine:
            bot = TelegramBotChannel(engine=engine, token=token)
            await bot.run_polling()

    try:
        asyncio.run(_run())
    except KeyboardInterrupt:
        console.print("\n[dim]Telegram bot stopped.[/dim]")


@app.command("telegram-allow")
def telegram_allow(
    user_id: Annotated[int, typer.Argument(help="Numeric Telegram user ID.")],
) -> None:
    """Allow a numeric Telegram user ID to control Pulse remotely."""
    import yaml

    settings_path = find_project_root() / "config" / "settings.yaml"
    raw = yaml.safe_load(settings_path.read_text(encoding="utf-8")) or {}
    tg = raw.setdefault("telegram", {})
    ids = [int(x) for x in tg.get("allowed_user_ids", [])]
    if user_id not in ids:
        ids.append(user_id)
    tg["allowed_user_ids"] = ids
    settings_path.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    console.print(f"[green]Authorized Telegram user ID {user_id}.[/green]")


@app.command("install-startup")
def install_startup() -> None:
    """Register Pulse Desktop (Tray + Alt+Space Overlay) to start quietly on Windows login."""
    from pulse.channels.startup import install_windows_startup

    cmd = install_windows_startup()
    console.print(f"[green]Registered Windows login startup:[/green] {cmd}")


@app.command("uninstall-startup")
def uninstall_startup() -> None:
    """Remove Pulse Desktop from Windows login startup."""
    from pulse.channels.startup import uninstall_windows_startup

    if uninstall_windows_startup():
        console.print("[green]Removed PulseDesktop from Windows startup.[/green]")
    else:
        console.print("[yellow]PulseDesktop startup entry was not registered.[/yellow]")


@app.command()
def serve(
    host: Annotated[str | None, typer.Option(help="Bind host (keep 127.0.0.1 for safety).")] = None,
    port: Annotated[int | None, typer.Option(help="Gateway port.")] = None,
) -> None:
    """Start the local FastAPI + WebSocket Pulse Gateway daemon."""
    settings = load_settings()
    bind_host = host or settings.gateway.host
    bind_port = port or settings.gateway.port
    console.print(f"[cyan]Starting Pulse Gateway on http://{bind_host}:{bind_port}[/cyan]")
    uvicorn.run("pulse.gateway.server:app", host=bind_host, port=bind_port, log_level="info")


@app.command()
def status() -> None:
    """Show system hardware metrics, gateway state, and loaded local Ollama models."""
    settings = load_settings()
    console.print(Panel(format_system_stats(), title="PC Resources"))

    async def _check() -> None:
        async with httpx.AsyncClient(timeout=1.5) as client:
            gw_state = "offline (start with `pulse serve`)"
            try:
                resp = await client.get(
                    f"http://{settings.gateway.host}:{settings.gateway.port}/health"
                )
                if resp.status_code == 200:
                    data = resp.json()
                    gw_state = (
                        f"running v{data['version']} (online={data['is_online']}, "
                        f"tools={data['tools_count']})"
                    )
            except Exception:
                pass
            running = await list_ollama_running(client, settings.ollama.base_url)
            loaded_txt = ", ".join(running) if running else "none (0 GB used)"
            console.print(f"Gateway: [cyan]{gw_state}[/cyan]")
            console.print(f"Ollama loaded RAM models: [yellow]{loaded_txt}[/yellow]")

    asyncio.run(_check())


@app.command()
def index(
    folder: Annotated[str, typer.Argument(help="Folder path to index into Pulse local RAG.")],
) -> None:
    """Incrementally index a local folder for offline document search."""
    from pulse.memory.rag import LocalRagIndex

    stats = LocalRagIndex().index_folder(folder)
    console.print(
        f"[green]Indexed {stats.root}:[/green] {stats.indexed_files} updated, "
        f"{stats.skipped_unchanged} unchanged, {stats.blocked_files} blocked, "
        f"{stats.total_chunks} total chunks."
    )


@app.command()
def memory(
    query: Annotated[str, typer.Argument(help="Optional search query.")] = "",
) -> None:
    """Inspect remembered facts or search past conversations."""
    from pulse.memory.store import MemoryStore

    store = MemoryStore()
    facts = store.recall_facts(query, limit=12)
    if facts:
        table = Table(title="Pulse Remembered Facts")
        table.add_column("Key", style="cyan")
        table.add_column("Value")
        table.add_column("Category")
        for f in facts:
            table.add_row(f.key, f.value, f.category)
        console.print(table)
    else:
        console.print("[dim]No remembered facts matching query.[/dim]")

    if query:
        hits = store.search_history(query, limit=5)
        for sid, role, txt in hits:
            console.print(f"[dim][{sid}/{role}][/dim] {txt[:180]}")


@app.command()
def skills() -> None:
    """List hot-reloadable SKILL.md playbooks discovered in skills/."""
    from pulse.memory.skills import SkillsLoader

    items = SkillsLoader().list_skills()
    if not items:
        console.print("[dim]No skills found.[/dim]")
        return
    table = Table(title="Pulse Skills")
    table.add_column("Skill", style="cyan")
    table.add_column("Triggers")
    table.add_column("Description")
    for s in items:
        table.add_row(s.name, ", ".join(s.triggers), s.description)
    console.print(table)


@app.command()
def audit(limit: Annotated[int, typer.Option("--limit", "-n")] = 15) -> None:
    """Inspect recent audited tool executions and security decisions."""
    entries = AuditLogger().recent(limit=limit)
    if not entries:
        console.print("[dim]No audit records yet.[/dim]")
        return
    table = Table(title=f"Pulse Audit Log (latest {len(entries)})")
    table.add_column("Time")
    table.add_column("Tool", style="cyan")
    table.add_column("Tier")
    table.add_column("Decision")
    table.add_column("OK")
    table.add_column("Args")
    for e in entries:
        ok_txt = "[green]yes[/green]" if e.ok else "[red]no[/red]"
        table.add_row(
            e.timestamp[11:19],
            e.tool_name,
            e.tier,
            e.decision,
            ok_txt,
            e.args_summary[:60],
        )
    console.print(table)


@app.command()
def unload() -> None:
    """Immediately unload any running Ollama models from RAM."""
    settings = load_settings()

    async def _do() -> None:
        async with httpx.AsyncClient(timeout=5.0) as client:
            unloaded = await unload_ollama_models(client, settings.ollama.base_url)
            if unloaded:
                console.print(f"[green]Unloaded:[/green] {', '.join(unloaded)}")
            else:
                console.print("[dim]No Ollama models were loaded.[/dim]")

    asyncio.run(_do())


@app.command()
def doctor() -> None:
    """Run full environment, hardware, API key, and Ollama diagnostics."""
    settings = load_settings()
    providers = load_providers()
    vault = SecretVault()
    vm = psutil.virtual_memory()

    table = Table(title=f"Pulse Doctor (v{__version__})")
    table.add_column("Check", style="cyan")
    table.add_column("Result")
    table.add_row("Project Root", str(find_project_root()))
    table.add_row("Python", sys.version.split()[0])
    table.add_row(
        "Memory",
        f"{vm.available / (1024**3):.2f} GB free / {vm.total / (1024**3):.2f} GB total",
    )

    async def _probe() -> tuple[bool, str]:
        async with httpx.AsyncClient(timeout=2.0) as client:
            try:
                r = await client.get(f"{settings.ollama.base_url.rstrip('/')}/api/tags")
                if r.status_code == 200:
                    models = [m["name"] for m in r.json().get("models", []) if "name" in m]
                    detail = ", ".join(models) if models else "reachable (no models pulled yet)"
                    return True, detail
                return False, f"HTTP {r.status_code}"
            except Exception:
                return False, "not running (on-demand fallback unavailable until Ollama starts)"

    ollama_ok, ollama_detail = asyncio.run(_probe())
    ollama_style = "green" if ollama_ok else "yellow"
    table.add_row("Ollama", f"[{ollama_style}]{ollama_detail}[/{ollama_style}]")

    for spec in providers.sorted_enabled():
        if spec.kind.value == "ollama":
            continue
        keys = vault.resolve_provider_keys(spec)
        status_txt = (
            f"[green]{len(keys)} key(s) ready[/green]"
            if keys
            else "[dim]not set (use `pulse vault set`)[/dim]"
        )
        table.add_row(f"API: {spec.name}", status_txt)

    tavily_ok = vault.get_secret("tavily") is not None
    search_txt = (
        "[green]Tavily + DuckDuckGo ready[/green]"
        if tavily_ok
        else "[green]DuckDuckGo zero-key ready[/green]"
    )
    table.add_row("Web Search", search_txt)
    stt_ready = any(
        vault.get_secret(s) is not None for s in ("deepgram", "sarvam", "groq", "gemini")
    )
    table.add_row(
        "Voice STT",
        "[green]Indian-accent cloud + offline ready[/green]"
        if stt_ready
        else "[yellow]Windows SAPI offline only (set gemini/groq/deepgram)[/yellow]",
    )
    table.add_row(
        "Voice TTS",
        f"[green]edge-tts ({settings.voice.tts_voice}) + SAPI fallback[/green]",
    )
    console.print(table)


@vault_app.command("set")
def vault_set(
    slot: Annotated[
        str,
        typer.Argument(help=f"Key slot name (e.g., {', '.join(KNOWN_VAULT_SLOTS[:5])})."),
    ],
) -> None:
    """Securely store an API key in Windows Credential Manager (masked input)."""
    secret = typer.prompt(f"Enter API key for '{slot}'", hide_input=True)
    vault = SecretVault()
    vault.set_secret(slot, secret)
    console.print(f"[green]Stored '{slot}' safely in Windows Credential Manager.[/green]")


@vault_app.command("list")
def vault_list() -> None:
    """List configured vault slots with masked previews."""
    vault = SecretVault()
    configured = vault.list_configured_slots()
    if not configured:
        console.print("[yellow]No keys stored in Windows Credential Manager yet.[/yellow]")
        console.print("Add one with: [cyan]pulse vault set gemini[/cyan]")
        return
    table = Table(title="Pulse Credential Vault")
    table.add_column("Slot", style="cyan")
    table.add_column("Value")
    for slot, masked in configured.items():
        table.add_row(slot, masked)
    console.print(table)


@vault_app.command("delete")
def vault_delete(slot: Annotated[str, typer.Argument(help="Slot name to delete.")]) -> None:
    """Delete an API key from Windows Credential Manager."""
    vault = SecretVault()
    if vault.delete_secret(slot):
        console.print(f"[green]Deleted '{slot}' from vault.[/green]")
    else:
        console.print(f"[yellow]No key found for '{slot}'.[/yellow]")


@vault_app.command("add-login")
def vault_add_login(
    site: Annotated[str, typer.Argument(help="Website/app domain (e.g., github.com).")],
    username: Annotated[str, typer.Option("--user", "-u", prompt=True)] = "",
) -> None:
    """Save a website/app login for blind-vault autofill (password stays invisible to AI)."""
    password = typer.prompt(f"Password for {site} ({username})", hide_input=True)
    vault = SecretVault()
    vault.set_login(site, username, password)
    console.print(f"[green]Saved encrypted login for '{site}' ({username}).[/green]")


@vault_app.command("list-logins")
def vault_list_logins() -> None:
    """List saved login sites & usernames (never displays passwords)."""
    vault = SecretVault()
    logins = vault.list_logins()
    if not logins:
        console.print("[yellow]No logins saved yet.[/yellow]")
        console.print("Add one with: [cyan]pulse vault add-login github.com[/cyan]")
        return
    table = Table(title="Pulse Blind-Fill Logins")
    table.add_column("Site", style="cyan")
    table.add_column("Username")
    for site, user in logins.items():
        table.add_row(site, user)
    console.print(table)


@vault_app.command("delete-login")
def vault_delete_login(site: Annotated[str, typer.Argument(help="Site to remove.")]) -> None:
    """Delete saved site credentials from Windows Credential Manager."""
    vault = SecretVault()
    if vault.delete_login(site):
        console.print(f"[green]Deleted login for '{site}'.[/green]")
    else:
        console.print(f"[yellow]No saved login found for '{site}'.[/yellow]")
