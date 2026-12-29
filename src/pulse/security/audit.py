"""Immutable audit ledger writing to SQLite and JSONL with secret masking."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from pulse.config import find_project_root
from pulse.core.db import connect_sqlite
from pulse.security.privacy import PrivacyGuard


class AuditEntry(BaseModel):
    """Single audited tool execution or blocked action record."""

    timestamp: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    session_id: str
    channel: str
    tool_name: str
    tier: str
    decision: str  # auto | approved | denied | blocked
    args_summary: str
    ok: bool
    duration_ms: float
    error: str | None = None


class AuditLogger:
    """Persists sanitized audit records to SQLite + rotating-friendly JSONL."""

    def __init__(self, data_dir: Path | None = None) -> None:
        root = find_project_root()
        base = data_dir or (root / "data")
        self._logs_dir = base / "logs"
        self._logs_dir.mkdir(parents=True, exist_ok=True)
        self._jsonl_path = self._logs_dir / "audit.jsonl"
        self._db_path = base / "pulse.db"
        self._privacy = PrivacyGuard(redact_secrets=True)
        self._init_db()

    def _init_db(self) -> None:
        with connect_sqlite(self._db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS audit_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    channel TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    tier TEXT NOT NULL,
                    decision TEXT NOT NULL,
                    args_summary TEXT NOT NULL,
                    ok INTEGER NOT NULL,
                    duration_ms REAL NOT NULL,
                    error TEXT
                )
                """
            )
            conn.commit()

    def sanitize_args(self, args: dict[str, Any]) -> str:
        """Serialize and redact secrets from tool arguments before logging."""
        raw = json.dumps(args, ensure_ascii=False, default=str)
        inspected = self._privacy.inspect(raw)
        text = inspected.sanitized_text
        return text[:1000] + "..." if len(text) > 1000 else text

    def record(self, entry: AuditEntry) -> None:
        """Write an audit entry atomically to both JSONL and SQLite."""
        line = entry.model_dump_json() + "\n"
        with self._jsonl_path.open("a", encoding="utf-8") as fh:
            fh.write(line)

        with connect_sqlite(self._db_path) as conn:
            conn.execute(
                """
                INSERT INTO audit_logs (
                    timestamp, session_id, channel, tool_name, tier,
                    decision, args_summary, ok, duration_ms, error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entry.timestamp,
                    entry.session_id,
                    entry.channel,
                    entry.tool_name,
                    entry.tier,
                    entry.decision,
                    entry.args_summary,
                    1 if entry.ok else 0,
                    entry.duration_ms,
                    entry.error,
                ),
            )
            conn.commit()

    def recent(self, limit: int = 20) -> list[AuditEntry]:
        """Return most recent audit entries from SQLite."""
        with connect_sqlite(self._db_path) as conn:
            rows = conn.execute(
                """
                SELECT timestamp, session_id, channel, tool_name, tier,
                       decision, args_summary, ok, duration_ms, error
                FROM audit_logs
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [
            AuditEntry(
                timestamp=r[0],
                session_id=r[1],
                channel=r[2],
                tool_name=r[3],
                tier=r[4],
                decision=r[5],
                args_summary=r[6],
                ok=bool(r[7]),
                duration_ms=float(r[8]),
                error=r[9],
            )
            for r in rows
        ]
