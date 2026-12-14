# Pulse

**Pulse** is a flash-fast, local-first hybrid AI PC agent for Windows (`v0.1.0`).

It keeps a lightweight persistent gateway on your laptop, runs instant local OS actions in `<20 ms`, routes general/online prompts through a **multi-API Cloud Flash waterfall** (Gemini primary + Groq, Cerebras, OpenRouter failover), and drops seamlessly to **on-demand local Ollama** when offline or tagged `#local`.

---

## v0.1.0 Features

- **Zero-LLM Sub-10ms Hybrid Auto-Router:** No wasted seconds asking a local model to decide where to send your prompt.
- **Tier 0 Instant Commands:** `time`, `date`, `system stats / ram / cpu / battery / disk`, `unload`, `help`.
- **Multi-API Waterfall Pool:** Automatic `429` cooldown rotation across multiple keys and providers (`Gemini` $\rightarrow$ `Groq` $\rightarrow$ `Cerebras` $\rightarrow$ `OpenRouter` $\rightarrow$ `Ollama`).
- **On-Demand Local Ollama (`keep_alive: 3m`):** Local models stay unloaded (`0 GB` RAM) until offline or `#local` private mode is used, plus instant `pulse unload`.
- **Pre-Cloud Privacy Shield:** Automatically detects `#local` / `#private` tags, sensitive paths (`.ssh`, `.env`), and scrubs API keys/tokens before anything leaves your PC.
- **Windows Credential Manager Vault:** API keys live encrypted in Windows Credential Manager (`pulse vault set gemini`), never in git-tracked files.
- **Localhost Gateway + Streaming CLI:** FastAPI + WebSocket server (`127.0.0.1:8765`) and Typer + Rich streaming terminal (`pulse ask`, `pulse chat`).

---

## Quick Start

```powershell
# 1. Store your Gemini API key securely (input is masked)
uv run pulse vault set gemini

# 2. Verify environment, Ollama, and configured providers
uv run pulse doctor

# 3. Ask one question or start interactive chat
uv run pulse ask "check system status"
uv run pulse ask "explain how vulkan accelerates iGPUs"
uv run pulse chat

# 4. (Optional) Keep the localhost daemon warm in the background
uv run pulse serve
```

Add additional providers anytime (`groq`, `cerebras`, `openrouter`, or extra keys like `gemini_2`):

```powershell
uv run pulse vault set groq
```

---

## Roadmap

- **`v0.1.0` (Current):** Core Gateway, Hybrid Router, Multi-API Waterfall, On-Demand Ollama, Vault, Streaming CLI
- **`v0.2.0`:** Live DuckDuckGo/Search Waterfall, Webpage Reader, Windows File/App/PowerShell Tools, 4-Tier Permission Gate & Audit Log
- **`v0.3.0`:** Indian-Accent Optimized Hands-Free Voice (`Hey Pulse` + STT/TTS + Barge-In) + `Alt+Space` Hotkey Bar + System Tray
- **`v0.4.0`:** Full Windows UI Automation, Playwright Browser Control, Blind-Vault Login Autofill & Safe Messaging
- **`v0.5.0`:** Episodic SQLite FTS5 Memory, Selective Local File RAG & Hot-Reloadable Markdown Skills
- **`v1.0.0`:** Telegram Mobile Remote Control, Startup Packaging & End-to-End Safety Evals
