# Pulse (`v1.5.0`)

**Pulse** is a flash-fast, local-first hybrid AI PC assistant for Windows (`v1.5.0`).

It pairs a lightweight background runtime (`0 MB` idle LLM RAM) with:
* **Sub-30ms Zero-LLM Tier 0 Shortcuts:** time, date, CPU/RAM/battery/disk, volume, brightness, dark/light mode, lock screen, media play/pause/±10s/fullscreen/captions, browser tabs, scrolling, zooming, minimize/maximize, show desktop, close photo, screenshot.
* **Domain-Scoped Cloud Flash Waterfall:** Sends only the **relevant tool subset** (typically 3–8 tools instead of ~30) to `Gemini 2.5 Flash` (`thinkingBudget: 0`) $\rightarrow$ `Groq` $\rightarrow$ `Cerebras` $\rightarrow$ `OpenRouter` with automatic `429` cooldown rotation.
* **On-Demand Local Ollama (`keep_alive: 3m`):** Stays unloaded (`0 GB` RAM) until offline or tagged `#local`.

---

## Key Capabilities (`v1.5.0`)

* **Indian-Accent Active Voice (`pulse voice --hands-free` / `--wake`):**
  * Zero-API local Windows `System.Speech` wake phrase (`"Hey Pulse"`, `"Ok Pulse"`, `"Pulse"`) + `12s` active follow-up conversation window.
  * Adaptive live barge-in (interrupt mid-sentence like Gemini Live) + sentence-by-sentence streaming `edge-tts` (`en-IN-NeerjaExpressiveNeural`) + Hinglish/Indian English voice confirmations.
* **Dynamic Windows App & Browser Discovery:** Automatically finds installed apps & Chromium browsers (Brave, Chrome, Edge, Vivaldi, Opera) via Windows `App Paths` registry, Start Menu, and `PATH` — zero hardcoded paths.
* **On-Demand See $\rightarrow$ Act $\rightarrow$ Verify Vision (`screen_inspect`, `screen_click_visual`, `screen_verify`):** Clicks any visible text, link, image, WhatsApp photo thumbnail, or `"Skip Ad"` button across any app, with privacy blocklisting for password/security windows.
* **Full PC Automation (Zero-Clipboard Typing):**
  * Native Win32 `SendInput` (`KEYEVENTF_UNICODE`) typing, `system_control` (CoreAudio volume, WMI brightness, theme, radios, power), `media_control`, `window_action`, UI Automation, Playwright dedicated browser profiles, blind-vault login autofill, and verified WhatsApp/Telegram messaging.
* **Concurrent SQLite WAL Memory, RAG & Skills:** Persistent FTS5 conversation/fact memory, incremental SHA-256 local file RAG, and hot-reloadable `skills/*/SKILL.md` playbooks.
* **Multi-Channel Access:** CLI/REPL, `Alt+Space` Spotlight overlay + System Tray (`pulse desktop`), Telegram mobile remote (`pulse telegram`), and quiet HKCU login startup (`pulse install-startup`).

---

## Quick Start

```powershell
cd C:\Users\aryan\pulse

# 1. Store your Gemini key securely (masked -> Windows Credential Manager)
.\.venv\Scripts\pulse.exe vault set gemini

# 2. Verify hardware, mic, keys, and providers
.\.venv\Scripts\pulse.exe doctor
.\.venv\Scripts\pulse.exe audio-test

# 3. Launch active voice, desktop overlay, or CLI
.\.venv\Scripts\pulse.exe voice --hands-free
.\.venv\Scripts\pulse.exe desktop
.\.venv\Scripts\pulse.exe chat
```
