# Pulse

**Pulse** is a flash-fast, local-first hybrid AI PC agent for Windows (`v0.3.0`).

It keeps a lightweight persistent gateway on your laptop, runs instant local OS actions in `<20 ms`, routes general/online prompts through a **multi-API Cloud Flash waterfall** (Gemini primary + Groq, Cerebras, OpenRouter failover) with **live web search, Windows PC tools, Indian-accent voice, and an `Alt+Space` floating overlay**, and drops seamlessly to **on-demand local Ollama** when offline or tagged `#local`.

---

## v0.3.0 Features

- **Indian-Accent Hands-Free Voice (`pulse voice`):** Adaptive silence detection + `Deepgram en-IN` / `Sarvam` / `Groq` / `Gemini` audio STT + `edge-tts` (`en-IN-NeerjaExpressiveNeural`) neural speech + spoken `[Yes/No]` confirmations + instant barge-in.
- **Global Hotkey Overlay & Tray (`pulse desktop`):** Press `Alt+Space` anywhere for a `<50 ms` Spotlight bar, `Ctrl+Shift+Space` for voice, `Ctrl+Shift+X` to stop speaking, plus a System Tray icon.

- **Zero-LLM Sub-10ms Hybrid Auto-Router:** Instant switching across Tier 0, Cloud Flash, and on-demand local Ollama.
- **Live Web Search & Webpage Reader:** Zero-key DuckDuckGo search (+ optional Tavily) and SSRF-protected webpage extraction (`trafilatura`).
- **Windows PC Tools:** File search/list/read (TXT/Code/PDF/DOCX)/write/move/Recycle-Bin trash, Start Menu app launcher, clipboard read/write, live system stats, scoped PowerShell runner, and zero-extra-RAM Windows OCR (`screen_ocr`).
- **4-Tier Permission Gate & Audit Ledger:** Auto-runs safe reads and workspace writes; prompts `[Approve]/[Deny]` over CLI or WebSocket for mutating/system actions; hard-blocks protected paths (`.ssh`, `.env`, `System32`); logs every action to SQLite + `audit.jsonl` (`pulse audit`).
- **Multi-API Waterfall + Vault:** Automatic `429` cooldown rotation (`Gemini` $\rightarrow$ `Groq` $\rightarrow$ `Cerebras` $\rightarrow$ `OpenRouter` $\rightarrow$ `Ollama`) with keys stored safely in Windows Credential Manager.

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
