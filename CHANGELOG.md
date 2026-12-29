# Changelog

All notable changes to **Pulse** are documented in this file.

## [1.7.0] - 2026-12-29

### Added & Optimized (Media/Far-Field Voice, Gossip Filter, Universal Context Actions)
- **Media-Aware Voice DSP & Far-Field AGC (`src/pulse/voice/audio_dsp.py`, `audio.py`):**
  - Live Windows speaker render peak detection via CoreAudio `IAudioMeterInformation` (cached 80 ms, `<0.3 ms`).
  - Automatically tightens VAD threshold (`media_vad_min_rms: 0.0022`) and `local_cmd` confidence (`0.86`) when music/video is playing, while lowering quiet-room threshold (`far_field_vad_min_rms: 0.00055`) for long-distance commands.
  - Smooth FFT voice-band bandpass filter (`155–3800 Hz` during media, `110–4200 Hz` quiet) + active-frame RMS AGC with soft `tanh` limiter (up to `18x` boost for quiet far-field speech without amplifying dead silence).
- **Automatic Command vs Gossip / Side-Talk Detection (`src/pulse/core/intent_gate.py`, `stt.py`, `voice_channel.py`):**
  - Instant 0 ms deterministic gate separating PC commands, active follow-ups, and English/Hinglish side conversation (`bhai`, `bro`, `yaar`, `mummy`, narrative talk, rambling movie dialogue).
  - Zero-extra-latency `[IGNORE]` tagging inside the single Gemini STT call to silently drop music lyrics, TV dialogue, and background gossip without replying or interrupting.
- **Universal Context-Aware Search & Zero-Clipboard Typing (`src/pulse/tools/context_actions.py`, `tier0.py`, `agent.py`):**
  - `<0.5 ms` foreground app detection injected into agent prompts and used directly by Tier 0.
  - `search <query>` detects whatever app is focused (YouTube `/`, WhatsApp contacts `Ctrl+F`, Telegram/Discord/Slack/Teams, Spotify, Netflix/Prime/Hotstar, VS Code/Antigravity/Cursor `Ctrl+Shift+F`, File Explorer `Ctrl+E`, browser `Ctrl+L`, or `Ctrl+F` fallback for every other app).
  - `search <query> in another tab` opens a new browser tab and searches Google.
  - `search <query> in chat` searches messages inside the active chat (`Ctrl+Shift+F` in WhatsApp Desktop, `Ctrl+F` elsewhere).
  - `type <text>` types directly via zero-clipboard Win32 `SendInput` (`KEYEVENTF_UNICODE`) into any focused input including password/app-lock screens, automatically redacting console/TTS output on sensitive titles.

## [1.6.0] - 2026-12-29

### Performance (Siri-Speed Voice & Direct Launch)
- **Local Closed-Grammar Command Recognizer (`src/pulse/voice/local_cmd.py`):** Persistent Windows `System.Speech` worker matches unambiguous Tier 0 voice commands (`minimize`, `mute`, `new tab`, `scroll down`, `open brave`, `open youtube in brave`) locally in ~9–70 ms (0 API cost, `>= 0.78` confidence) with full fallthrough to Indian-accent cloud STT for everything else.
- **Direct Instant Tier 0 App, Window & Browser-URL Intents (`src/pulse/core/tier0.py`, `windows_os.py`):**
  - `open <site> in <browser>` (e.g., `"open youtube in brave"`) launches the dynamically discovered browser directly (~15 ms, bypassing Playwright startup and 2 LLM calls).
  - `open <app>` dynamically resolves App Paths, Start Menu shortcuts, and UWP URI protocols (`whatsapp:`) in ~15 ms (scripts/installers still gated).
  - `minimize/maximize/restore [this window|<app>]`, `switch to <app>`, `snap left/right`, and `close this window` execute instantly in ~5 ms without LLM calls.
- **Persistent PCM TTS Phrase Cache (`src/pulse/voice/tts.py`, `voice_channel.py`):** Caches short spoken acknowledgements (`<= 6 words`) in RAM + `data/tts_cache/` (eliminating 1.7–5.6 s `edge-tts` wait on `"Minimized."`, `"Opened."`, `"Done."`, `"Muted."`, etc.) with background startup pre-warming.
- **Gemini `3.5-flash-lite` STT & Broken Fallback Fix (`src/pulse/voice/stt.py`, `config/providers.yaml`):** Switched cloud audio STT primary to `gemini-3.5-flash-lite` (1,670 ms vs 2,340–4,506 ms on `2.5-flash`), kept `2.5-flash` as primary text LLM (541 ms warm), and replaced 404ing `gemini-2.5-flash-lite` fallback with `gemini-3.5-flash-lite`.
- **Adaptive VAD & Startup Warmup (`src/pulse/voice/audio.py`, `voice_channel.py`, `config.py`, `settings.yaml`):** Short-command `fast_silence_duration_ms: 480` (vs `750 ms` for longer utterances, saving ~420 ms per command), 2-block noise calibration, overlapped short chime, and background TLS + recognizer + TTS warmup on hands-free start.
- **Snappier Playwright Waits (`src/pulse/tools/browser.py`):** Reduced post-navigate/click/type settle delays (`400 -> 150 ms`, `500 -> 250 ms`, `600 -> 300 ms`).

## [1.5.0] - 2026-12-29

### Performance & Optimization
- **Domain-Scoped Tool Routing (`src/pulse/tools/registry.py`, `agent.py`):** Sends only matched tool domains (typically 3–8 schemas instead of all ~30), significantly reducing prompt tokens, Gemini TTFT latency, and mis-selected tools.
- **Expanded Sub-30ms Zero-LLM Tier 0 (`src/pulse/core/tier0.py`):** Direct instant execution (zero API call) for single-intent volume, brightness, dark/light mode, lock screen, media playback (±10s, pause/resume, fullscreen, captions, next episode), window/tab/scroll/zoom actions, close photo, and screenshot. Updated `help` banner to use dynamic `__version__`.
- **SQLite WAL Mode (`src/pulse/core/db.py`):** Shared `connect_sqlite()` helper enabling `WAL`, `synchronous=NORMAL`, and `busy_timeout=5000` across `AuditLogger`, `MemoryStore`, and `LocalRagIndex`.
- **TTL & mtime Caches:** Added in-memory caching to `SecretVault` (120s TTL + mtime `.env` cache, invalidated on mutation), `windows_os.py` (60s App Paths & Start Menu cache), `SkillsLoader` (mtime hot-reload cache), and `voice/audio.py` (15s audio device rate cache).
- **Deduplication & Hygiene:** Shared `resolve_gemini_keys()` across `stt.py` and `vision.py`, removed unused `pynput.*` mypy override note in `pyproject.toml`, and refreshed `README.md`.

## [1.4.0] - 2026-12-21

### Added
- **Everyday PC & Window Manager (`src/pulse/tools/window_manager.py`):** Instant `window_action` tool covering `list_windows`, `minimize`/`maximize`/`restore`/`focus`/`close`/`snap_left`/`snap_right`, `minimize_all`, browser tab controls (`new_tab`, `close_tab`, `reopen_tab`, `next_tab`, `prev_tab`, `refresh`, `go_back`, `go_forward`, `address_bar`, `find_on_page`), scrolling, zooming, `press_escape` (close photos/popups), `undo`/`redo`/`select_all`/`save`, `switch_app`, `task_view`, and `screenshot_save`.
- **Universal Visual Clicking Hint:** Updated `screen_click_visual` and persona to handle clicking any visible text, link, image, WhatsApp photo thumbnail, or close button in any open browser or app.

## [1.3.0] - 2026-12-21

### Added
- **On-Demand See -> Act -> Verify Vision Engine (`src/pulse/tools/vision.py`):** `screen_inspect`, `screen_click_visual`, and `screen_verify` using compressed `1280px` JPEG + Gemini 2.5 Flash Vision (`thinkingBudget: 0`), with privacy window blocklist (`blocked_capture_titles` in `config/permissions.yaml`).
- **Video & Web-Series Playback Control (`src/pulse/tools/media_control.py`):** Instant `play_pause`, `forward_10`/`backward_10`, custom seek seconds, `fullscreen`, `exit_fullscreen`, `mute_video`, `captions_toggle`, `next_episode`, `speed_up`/`speed_down`, and vision-powered `skip_ad` / `skip_intro`.
- **Upgraded WhatsApp Desktop Flow (`src/pulse/tools/messaging.py`):** Waits for WhatsApp window readiness, uses zero-clipboard Unicode typing, selects first search result with `{Down}+{Enter}`, and encourages `screen_verify` confirmation.

## [1.2.0] - 2026-12-21

### Added
- **Native Windows `system_control` tool (`src/pulse/tools/system_control.py`):**
  - Instant (no confirmation): Volume (`get`/`set`/`up`/`down`/`mute`/`unmute`/`toggle_mute` via CoreAudio COM), Brightness (`get`/`set`/`up`/`down` via WMI), Media keys (`play_pause`/`next`/`prev`/`stop`), Dark/Light theme (`winreg` + `WM_SETTINGCHANGE`), Lock screen, and `cancel_shutdown`.
  - With `[y/N]` confirmation: `sleep`, `restart`, `shutdown`, and `wifi_on/off` / `bluetooth_on/off` (WinRT `Radio` API).

## [1.1.0] - 2026-12-16

### Changed & Added (Voice & Active Communication)
- **Streaming Sentence-by-Sentence TTS (`src/pulse/voice/tts.py`):** Prefetches and plays each completed sentence while subsequent tokens stream, stripping markdown/URLs cleanly for natural speech.
- **Active Full-Duplex Barge-In (`src/pulse/voice/audio.py`):** Monitors sustained mic speech (`>=200ms` above echo threshold) during TTS playback so you can interrupt Pulse naturally mid-sentence.
- **Zero-API Local Wake Gate & 12s Active Follow-Up (`src/pulse/voice/wake.py`, `voice_channel.py`):** Uses Windows `System.Speech` keyword grammar locally for `"Hey Pulse"`, then keeps active follow-up conversation open for `12s` without repeating the wake phrase.
- **Bluetooth/Speaker Rate Resilience & `pulse audio-test`:** Auto-resamples output PCM when hardware rejects `24 kHz`, expands Hinglish voice confirmations (`haanji`, `bilkul`, `rehne do`, `band karo`), and adds `pulse audio-test`.

## [1.0.0] - 2026-12-15

### Added
- **Telegram Mobile Remote Control (`src/pulse/channels/telegram_channel.py`):** Outbound long-polling bot with strict numeric `allowed_user_ids` allowlist (`pulse telegram-allow <id>`) and inline `[Approve]/[Deny]` buttons.
- **Windows Login Startup (`src/pulse/channels/startup.py`, `tray_entry.py`):** Zero-UAC HKCU Run registration launching `PulseDesktopApp` quietly via `pythonw.exe` (`pulse install-startup`, `pulse uninstall-startup`).
- **Safety, Latency & Prompt-Injection Eval Suite (`tests/evals/test_v1_evals.py`):** Verifies sub-15ms routing latency, prompt-injection & phishing defense, and Telegram remote authorization.

## [0.5.0] - 2026-12-15

### Added
- **Episodic Memory (`src/pulse/memory/store.py`):** Persistent SQLite + FTS5 conversation history across sessions and explicit long-term facts (`memory_remember`, `memory_recall`, `pulse memory`).
- **Selective Local File RAG (`src/pulse/memory/rag.py`):** Incremental SHA-256 deduplicated indexing (`.txt`, `.md`, `.py`, `.pdf`, `.docx`, `.json`, `.yaml`) with SQLite FTS5 BM25 search (`rag_index`, `rag_search`, `pulse index`).
- **Hot-Reloadable Markdown Skills (`src/pulse/memory/skills.py`):** Trigger-matched `skills/*/SKILL.md` playbooks including `morning_brief`, `downloads_organizer`, and `yt_studio_bridge` (`pulse skills`).

## [0.4.0] - 2026-12-15

### Added
- **Desktop UI Automation (`src/pulse/tools/ui_automation.py`):** `ui_inspect`, `ui_click`, `ui_type`, and `ui_hotkey` via Windows UI Automation (`uiautomation`) and `pyautogui`.
- **Dedicated Browser Agent (`src/pulse/tools/browser.py`):** Playwright automation using an isolated persistent Chrome/Edge profile (`data/browser_profile/`) with numbered interactive DOM snapshots.
- **Blind-Vault Login Autofill (`pulse vault add-login`):** Encrypted Windows Credential Manager logins with anti-phishing domain check and mandatory confirmation; passwords never reach any LLM or log.
- **Safe Messaging (`src/pulse/tools/messaging.py`):** Draft $\rightarrow$ Confirm $\rightarrow$ Send for WhatsApp Desktop and Telegram.

## [0.3.0] - 2026-12-15

### Added
- **Indian-Accent Optimized Voice Pipeline:** Adaptive RMS VAD microphone recording, STT waterfall (`Deepgram en-IN` $\rightarrow$ `Sarvam saarika` $\rightarrow$ `Groq whisper-large-v3-turbo` $\rightarrow$ `Gemini` native inline audio $\rightarrow$ offline `faster-whisper`/Windows SAPI), and interruptible `edge-tts` (`en-IN-NeerjaExpressiveNeural`) + Windows SAPI playback with voice barge-in.
- **Hands-Free Voice Channel (`pulse voice`):** Push-to-Talk or continuous `--hands-free` / `--wake` (`Hey Pulse`) mode with Indian English & Hinglish spoken `[yes/no]` confirmations.
- **Floating Spotlight Overlay (`Alt+Space`) & System Tray (`pulse desktop`):** Lightweight Tkinter command bar with inline `[Approve]` / `[Deny]` buttons, mode cycler, voice button, `pystray` menu, and global hotkeys (`Alt+Space`, `Ctrl+Shift+Space`, `Ctrl+Shift+X`).

## [0.2.1] - 2026-12-15

### Changed
- Updated default persona (`config/personas/default.md`) for Siri-style concise responses and ultra-short web search summaries.
- Added `confirm_all_system_actions: true` in `config/permissions.yaml` so PowerShell, app launching, clipboard writes, and file writes/moves/deletions always prompt `[y/N]` confirmation.

## [0.2.0] - 2026-12-14

### Added
- Native multi-step tool calling across Gemini (`functionCall` + `thoughtSignature`), OpenAI-compatible APIs (`Groq`, `Cerebras`, `OpenRouter`), and local `Ollama`.
- Live Web Search Waterfall (`Tavily` optional $\rightarrow$ `DuckDuckGo` zero-key fallback) and SSRF-safe `web_fetch` webpage reader (`trafilatura`).
- Windows PC tool suite: filesystem read/search/write/move/Recycle-Bin trash (supporting TXT/code/PDF/DOCX), Start Menu app discovery & launcher, native clipboard, live `sys_info`, scoped PowerShell runner, and built-in Windows WinRT `screen_ocr`.
- 4-tier `PolicyEngine` (`config/permissions.yaml`) with protected secret/system path blocks, shell safety rules, SSRF guard, interactive CLI/WebSocket approval gates, and dual SQLite + JSONL `AuditLogger` (`pulse audit`, `GET /v1/audit`).

## [0.1.0] - 2026-12-14

### Added
- Initialized standalone `pulse` Python 3.12 repository with `uv` and strict `mypy` / `ruff` / `pytest` configuration.
- Implemented persistent localhost FastAPI + WebSocket gateway (`127.0.0.1:8765`) with `/health`, `/v1/chat`, `/v1/providers`, `/v1/models/unload`, and `/v1/ws`.
- Added zero-LLM sub-10ms `HybridRouter`, asynchronous `NetworkMonitor`, and deterministic `Tier0Executor` (`time`, `date`, `system_stats`, `unload`, `help`).
- Built multi-API `WaterfallExecutor` supporting Gemini (with `x-goog-api-key` header + model fallback), OpenAI-compatible providers (`Groq`, `Cerebras`, `OpenRouter`), per-key cooldown tracking, and on-demand local `Ollama` fallback (`keep_alive: 3m`).
- Added Windows Credential Manager `SecretVault`, pre-cloud `PrivacyGuard`, pre-push secret scanner (`scripts/check_secrets.py`), and Typer/Rich CLI (`ask`, `chat`, `serve`, `status`, `unload`, `doctor`, `vault`).
