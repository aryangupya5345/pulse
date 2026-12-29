"""Persistent SQLite + FTS5 episodic conversation history and long-term user facts."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel

from pulse.config import find_project_root
from pulse.core.db import connect_sqlite
from pulse.core.schemas import ChatMessage


class MemoryFact(BaseModel):
    """Explicit remembered fact or preference."""

    key: str
    value: str
    category: str
    updated_at: str


def _fts_query(raw: str) -> str:
    tokens = re.findall(r"[A-Za-z0-9_]+", raw)
    return " OR ".join(tokens[:12]) if tokens else ""


class MemoryStore:
    """Zero-extra-RAM SQLite + FTS5 episodic and long-term fact memory."""

    def __init__(self, db_path: Path | None = None) -> None:
        root = find_project_root()
        base = root / "data"
        base.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path or (base / "pulse.db")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _init_schema(self) -> None:
        with connect_sqlite(self.db_path) as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS chat_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    channel TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    timestamp TEXT NOT NULL
                );
                CREATE VIRTUAL TABLE IF NOT EXISTS chat_messages_fts USING fts5(
                    content,
                    content='chat_messages',
                    content_rowid='id'
                );
                CREATE TRIGGER IF NOT EXISTS chat_messages_ai AFTER INSERT ON chat_messages BEGIN
                    INSERT INTO chat_messages_fts(rowid, content) VALUES (new.id, new.content);
                END;

                CREATE TABLE IF NOT EXISTS memory_facts (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    category TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE VIRTUAL TABLE IF NOT EXISTS memory_facts_fts USING fts5(
                    key,
                    value,
                    category
                );
                """
            )
            conn.commit()

    def append_turn(
        self, session_id: str, channel: str, user_text: str, assistant_text: str
    ) -> None:
        """Persist a completed user + assistant turn to SQLite + FTS5."""
        now = datetime.now(UTC).isoformat()
        with connect_sqlite(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO chat_messages (session_id, channel, role, content, timestamp)
                VALUES (?, ?, 'user', ?, ?)
                """,
                (session_id, channel, user_text, now),
            )
            conn.execute(
                """
                INSERT INTO chat_messages (session_id, channel, role, content, timestamp)
                VALUES (?, ?, 'assistant', ?, ?)
                """,
                (session_id, channel, assistant_text, now),
            )
            conn.commit()

    def load_recent(self, session_id: str, limit: int = 24) -> list[ChatMessage]:
        """Load the most recent messages for a session in chronological order."""
        with connect_sqlite(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT role, content, timestamp
                FROM chat_messages
                WHERE session_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (session_id, limit),
            ).fetchall()
        out: list[ChatMessage] = []
        for role, content, ts in reversed(rows):
            if role in ("user", "assistant", "system"):
                out.append(
                    ChatMessage(
                        role=role,
                        content=str(content),
                        timestamp=datetime.fromisoformat(str(ts)),
                    )
                )
        return out

    def search_history(self, query: str, limit: int = 5) -> list[tuple[str, str, str]]:
        """Full-text BM25 search across past conversations."""
        q = _fts_query(query)
        if not q:
            return []
        with connect_sqlite(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT m.session_id, m.role, m.content
                FROM chat_messages_fts f
                JOIN chat_messages m ON m.id = f.rowid
                WHERE chat_messages_fts MATCH ?
                ORDER BY bm25(chat_messages_fts)
                LIMIT ?
                """,
                (q, limit),
            ).fetchall()
        return [(str(r[0]), str(r[1]), str(r[2])) for r in rows]

    def remember_fact(self, key: str, value: str, category: str = "general") -> MemoryFact:
        """Upsert an explicit long-term user fact or preference."""
        clean_key = key.strip().lower()
        clean_val = value.strip()
        clean_cat = category.strip().lower() or "general"
        now = datetime.now(UTC).isoformat()
        with connect_sqlite(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO memory_facts (key, value, category, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    category = excluded.category,
                    updated_at = excluded.updated_at
                """,
                (clean_key, clean_val, clean_cat, now),
            )
            conn.execute("DELETE FROM memory_facts_fts WHERE key = ?", (clean_key,))
            conn.execute(
                "INSERT INTO memory_facts_fts (key, value, category) VALUES (?, ?, ?)",
                (clean_key, clean_val, clean_cat),
            )
            conn.commit()
        return MemoryFact(key=clean_key, value=clean_val, category=clean_cat, updated_at=now)

    def recall_facts(self, query: str = "", limit: int = 8) -> list[MemoryFact]:
        """Search remembered facts via FTS5, or return most recent facts if query empty."""
        q = _fts_query(query)
        with connect_sqlite(self.db_path) as conn:
            if not q:
                rows = conn.execute(
                    """
                    SELECT key, value, category, updated_at
                    FROM memory_facts
                    ORDER BY updated_at DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT m.key, m.value, m.category, m.updated_at
                    FROM memory_facts_fts f
                    JOIN memory_facts m ON m.key = f.key
                    WHERE memory_facts_fts MATCH ?
                    ORDER BY bm25(memory_facts_fts)
                    LIMIT ?
                    """,
                    (q, limit),
                ).fetchall()
        return [
            MemoryFact(key=str(r[0]), value=str(r[1]), category=str(r[2]), updated_at=str(r[3]))
            for r in rows
        ]

    def forget_fact(self, key: str) -> bool:
        """Remove a remembered fact by key."""
        clean_key = key.strip().lower()
        with connect_sqlite(self.db_path) as conn:
            cur = conn.execute("DELETE FROM memory_facts WHERE key = ?", (clean_key,))
            conn.execute("DELETE FROM memory_facts_fts WHERE key = ?", (clean_key,))
            conn.commit()
            return cur.rowcount > 0
