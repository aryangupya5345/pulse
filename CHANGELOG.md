# Changelog

All notable changes to **Pulse** are documented in this file.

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
