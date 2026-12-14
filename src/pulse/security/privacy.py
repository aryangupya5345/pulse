"""Pre-cloud privacy detection and secret redaction firewall."""

from __future__ import annotations

import re

from pydantic import BaseModel, Field

_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "private_key_block",
        re.compile(
            r"-----BEGIN [A-Z ]+ PRIVATE KEY-----[\s\S]*?-----END [A-Z ]+ PRIVATE KEY-----"
        ),
    ),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{30,45}\b")),
    ("openai_or_sk_key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b")),
    ("groq_key", re.compile(r"\bgsk_[A-Za-z0-9]{20,}\b")),
    ("github_pat", re.compile(r"\b(?:ghp|gho|ghu|ghs)_[A-Za-z0-9]{20,}\b")),
    ("github_fine_pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
)

_SENSITIVE_PATH_PATTERN = re.compile(
    r"(?i)(?:\.ssh[/\\]|id_rsa|id_ed25519|credentials\.json|login\s+data|\\\.env\b|/\.env\b)"
)


class PrivacyResult(BaseModel):
    """Outcome of inspecting user input before routing."""

    sanitized_text: str
    redactions_count: int = 0
    force_local: bool = False
    reasons: list[str] = Field(default_factory=list)


class PrivacyGuard:
    """Detects private tags/paths and scrubs secret tokens before cloud transmission."""

    def __init__(
        self,
        force_local_tags: list[str] | None = None,
        redact_secrets: bool = True,
    ) -> None:
        tags = force_local_tags or ["#local", "#private", "#offline"]
        self._tags = tuple(tag.lower() for tag in tags)
        self._redact = redact_secrets

    def inspect(self, text: str) -> PrivacyResult:
        """Inspect text for forced-local markers, sensitive paths, and secret strings."""
        lowered = text.lower()
        reasons: list[str] = []
        force_local = False

        for tag in self._tags:
            if re.search(rf"(?<!\w){re.escape(tag)}(?!\w)", lowered):
                force_local = True
                reasons.append(f"tag:{tag}")

        if _SENSITIVE_PATH_PATTERN.search(text):
            force_local = True
            reasons.append("sensitive_path")

        sanitized = text
        redactions = 0
        if self._redact:
            for label, pattern in _SECRET_PATTERNS:
                sanitized, count = pattern.subn("[REDACTED_SECRET]", sanitized)
                if count > 0:
                    redactions += count
                    reasons.append(f"redacted:{label}")

        cleaned_text = self._strip_control_tags(sanitized) if force_local else sanitized
        return PrivacyResult(
            sanitized_text=cleaned_text or sanitized,
            redactions_count=redactions,
            force_local=force_local,
            reasons=reasons,
        )

    def _strip_control_tags(self, text: str) -> str:
        result = text
        for tag in self._tags:
            result = re.sub(rf"(?i)(?<!\w){re.escape(tag)}(?!\w)\s*", "", result)
        return " ".join(result.split())
