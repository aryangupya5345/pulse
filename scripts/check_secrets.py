"""Pre-push secret scanner to prevent accidentally committing API keys to GitHub."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Google API Key", re.compile(r"AIza[0-9A-Za-z_-]{30,45}")),
    ("Groq Key", re.compile(r"gsk_[A-Za-z0-9]{20,}")),
    ("OpenAI / SK Key", re.compile(r"sk-[A-Za-z0-9_-]{24,}")),
    ("GitHub PAT", re.compile(r"(?:ghp|gho|ghu|ghs)_[A-Za-z0-9]{20,}")),
    ("GitHub Fine PAT", re.compile(r"github_pat_[A-Za-z0-9_]{20,}")),
    ("Private Key Header", re.compile(r"-----BEGIN [A-Z ]+ PRIVATE KEY-----")),
)

_ALLOWLIST_FILES = {
    "src/pulse/security/privacy.py",
    "scripts/check_secrets.py",
    "tests/test_vault_privacy.py",
}


def scan_tracked_files(repo_root: Path) -> list[str]:
    """Scan git-tracked files for leaked credentials."""
    out = subprocess.check_output(
        ["git", "-C", str(repo_root), "ls-files"], text=True
    )
    findings: list[str] = []
    for rel in out.splitlines():
        norm = rel.replace("\\", "/")
        if norm in _ALLOWLIST_FILES:
            continue
        file_path = repo_root / rel
        if not file_path.is_file():
            continue
        try:
            content = file_path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for label, pattern in _PATTERNS:
            if pattern.search(content):
                findings.append(f"{norm}: matched {label}")
    return findings


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    issues = scan_tracked_files(root)
    if issues:
        print("SECRET SCAN FAILED:", file=sys.stderr)
        for item in issues:
            print(f"  - {item}", file=sys.stderr)
        sys.exit(1)
    print("Secret scan clean: 0 leaks detected across tracked files.")
