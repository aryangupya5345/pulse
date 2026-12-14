# Changelog

All notable changes to **Pulse** are documented in this file.

## [0.1.0] - 2026-12-14

### Added
- Initialized standalone `pulse` Python 3.12 repository with `uv` and strict `mypy` / `ruff` / `pytest` configuration.
- Implemented persistent localhost FastAPI + WebSocket gateway (`127.0.0.1:8765`) with `/health`, `/v1/chat`, `/v1/providers`, `/v1/models/unload`, and `/v1/ws`.
- Added zero-LLM sub-10ms `HybridRouter`, asynchronous `NetworkMonitor`, and deterministic `Tier0Executor` (`time`, `date`, `system_stats`, `unload`, `help`).
- Built multi-API `WaterfallExecutor` supporting Gemini (with `x-goog-api-key` header + model fallback), OpenAI-compatible providers (`Groq`, `Cerebras`, `OpenRouter`), per-key cooldown tracking, and on-demand local `Ollama` fallback (`keep_alive: 3m`).
- Added Windows Credential Manager `SecretVault`, pre-cloud `PrivacyGuard`, pre-push secret scanner (`scripts/check_secrets.py`), and Typer/Rich CLI (`ask`, `chat`, `serve`, `status`, `unload`, `doctor`, `vault`).
