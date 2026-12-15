# Pulse (`v1.0.0`)

**Pulse** is a flash-fast, local-first hybrid AI PC assistant for Windows (`v1.0.0`).

It pairs a lightweight background runtime (`<120 MB` idle) with a **zero-LLM sub-10ms hybrid router**:
* **Tier 0 Instant (`<20 ms`):** Local clock, CPU/RAM/battery/disk stats, RAM unload, shortcuts.
* **Cloud Flash Waterfall:** `Gemini` (primary, `thinkingBudget: 0` for instant TTFT) $\rightarrow$ `Groq` $\rightarrow$ `Cerebras` $\rightarrow$ `OpenRouter` with automatic `429` cooldown rotation + multi-key support.
* **On-Demand Local Ollama (`keep_alive: 3m`):** Stays unloaded (`0 GB` RAM) until offline or tagged `#local`.

---

## Channels & Capabilities (`v1.0.0`)

1. **CLI & Streaming REPL (`pulse ask`, `pulse chat`):** Siri-style ultra-short responses by default, full details on request.
2. **Indian-Accent Hands-Free Voice (`pulse voice`):** Adaptive silence VAD + `Deepgram en-IN` / `Sarvam` / `Groq` / `Gemini` audio STT + `edge-tts en-IN` neural voice + spoken `[Yes/No]` confirmations + barge-in.
3. **Spotlight Overlay & System Tray (`pulse desktop`):** `Alt+Space` floating command bar, `Ctrl+Shift+Space` voice trigger, `Ctrl+Shift+X` stop speaking, inline `[Approve]/[Deny]`, and tray `"Unload Local Ollama RAM"`.
4. **Full PC, Browser & Blind-Vault Automation:**
   * Live Web Search (`Tavily` optional $\rightarrow$ `DuckDuckGo` zero-key) & SSRF-safe `web_fetch`.
   * Filesystem tools (`TXT/Code/PDF/DOCX`, Recycle Bin trash), Start Menu app launcher, clipboard, scoped PowerShell, built-in Windows OCR (`0 MB` extra AI RAM).
   * Windows UI Automation (`ui_inspect`, `ui_click`, `ui_type`, `ui_hotkey`).
   * Dedicated Playwright Chrome/Edge profile (`browser_navigate`, `snapshot`, `click`, `type`, `browser_fill_login` with anti-phishing domain check & local Windows Credential Manager vault).
   * Safe Draft $\rightarrow$ Confirm $\rightarrow$ Send messaging (`WhatsApp` & `Telegram`).
5. **Episodic Memory, Selective File RAG & Skills (`pulse memory`, `pulse index`, `pulse skills`):** SQLite FTS5 memory, SHA-256 incremental document indexing, and hot-reloadable `skills/*/SKILL.md` playbooks.
6. **Telegram Remote Control (`pulse telegram`):** Outbound long-polling with strict numeric user allowlist (`pulse telegram-allow <id>`) and inline `[Approve]/[Deny]` buttons.
7. **Windows Login Startup (`pulse install-startup`):** Quiet `pythonw.exe` background launch via HKCU Run registry.

---

## Quick Start

```powershell
cd C:\Users\aryan\pulse

# 1. Save your Gemini key securely (masked prompt -> Windows Credential Manager)
.\.venv\Scripts\pulse.exe vault set gemini

# 2. Check environment, keys, and Ollama
.\.venv\Scripts\pulse.exe doctor

# 3. Try CLI, Voice, or Desktop Overlay (Alt+Space)
.\.venv\Scripts\pulse.exe ask "what time is it"
.\.venv\Scripts\pulse.exe chat
.\.venv\Scripts\pulse.exe voice --hands-free
.\.venv\Scripts\pulse.exe desktop
```
