"""Selective local file RAG with SHA-256 incremental indexing and SQLite FTS5 BM25 search."""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel

from pulse.config import find_project_root
from pulse.core.db import connect_sqlite
from pulse.security.policy import PolicyEngine

_SUPPORTED_EXTS = {".txt", ".md", ".py", ".json", ".yaml", ".yml", ".csv", ".pdf", ".docx"}
_MAX_FILE_BYTES = 5 * 1024 * 1024


class IndexStats(BaseModel):
    """Summary of an incremental folder indexing pass."""

    root: str
    indexed_files: int
    skipped_unchanged: int
    blocked_files: int
    total_chunks: int


class RagHit(BaseModel):
    """Single retrieved document chunk."""

    path: str
    chunk_index: int
    content: str


def _extract_text(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        from pypdf import PdfReader

        reader = PdfReader(str(path))
        return "\n\n".join((p.extract_text() or "").strip() for p in reader.pages[:40])
    if suffix == ".docx":
        from docx import Document

        doc = Document(str(path))
        return "\n".join(p.text for p in doc.paragraphs if p.text.strip())
    return path.read_text(encoding="utf-8", errors="ignore")


def _chunk_text(text: str, chunk_size: int = 800, overlap: int = 120) -> list[str]:
    cleaned = "\n".join(line.rstrip() for line in text.splitlines()).strip()
    if not cleaned:
        return []
    if len(cleaned) <= chunk_size:
        return [cleaned]
    chunks: list[str] = []
    step = max(100, chunk_size - overlap)
    for start in range(0, len(cleaned), step):
        piece = cleaned[start : start + chunk_size].strip()
        if piece:
            chunks.append(piece)
        if start + chunk_size >= len(cleaned):
            break
    return chunks


class LocalRagIndex:
    """Zero-overhead embedded document index using SQLite FTS5 + SHA-256 deduplication."""

    def __init__(self, db_path: Path | None = None, policy: PolicyEngine | None = None) -> None:
        root = find_project_root()
        base = root / "data"
        base.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path or (base / "pulse.db")
        self.policy = policy or PolicyEngine()
        self._init_schema()

    def _init_schema(self) -> None:
        with connect_sqlite(self.db_path) as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS rag_files (
                    path TEXT PRIMARY KEY,
                    sha256 TEXT NOT NULL,
                    chunk_count INTEGER NOT NULL,
                    indexed_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS rag_chunks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    path TEXT NOT NULL,
                    chunk_index INTEGER NOT NULL,
                    content TEXT NOT NULL
                );
                CREATE VIRTUAL TABLE IF NOT EXISTS rag_chunks_fts USING fts5(
                    content,
                    content='rag_chunks',
                    content_rowid='id'
                );
                CREATE TRIGGER IF NOT EXISTS rag_chunks_ai AFTER INSERT ON rag_chunks BEGIN
                    INSERT INTO rag_chunks_fts(rowid, content) VALUES (new.id, new.content);
                END;
                CREATE TRIGGER IF NOT EXISTS rag_chunks_ad AFTER DELETE ON rag_chunks BEGIN
                    INSERT INTO rag_chunks_fts(rag_chunks_fts, rowid, content)
                    VALUES ('delete', old.id, old.content);
                END;
                """
            )
            conn.commit()

    def index_folder(self, folder: str | Path) -> IndexStats:
        """Incrementally index supported files inside folder, skipping unchanged hashes."""
        root = Path(folder).expanduser().resolve()
        if not root.exists() or not root.is_dir():
            raise FileNotFoundError(f"Folder not found: {root}")
        blocked_root = self.policy.is_blocked_path(root)
        if blocked_root is not None:
            raise PermissionError(blocked_root)

        indexed = 0
        skipped = 0
        blocked = 0
        total_chunks = 0
        now = datetime.now(UTC).isoformat()

        with connect_sqlite(self.db_path) as conn:
            existing = {
                str(r[0]): (str(r[1]), int(r[2]))
                for r in conn.execute("SELECT path, sha256, chunk_count FROM rag_files").fetchall()
            }

            ignored_dirs = {".git", ".venv", "__pycache__", "node_modules"}
            for candidate in root.rglob("*"):
                if not candidate.is_file():
                    continue
                if any(part in ignored_dirs for part in candidate.parts):
                    continue
                if self.policy.is_blocked_path(candidate) is not None:
                    blocked += 1
                    continue
                if candidate.suffix.lower() not in _SUPPORTED_EXTS:
                    continue
                try:
                    if candidate.stat().st_size > _MAX_FILE_BYTES:
                        continue
                    raw_bytes = candidate.read_bytes()
                except OSError:
                    continue

                digest = hashlib.sha256(raw_bytes).hexdigest()
                path_str = str(candidate)
                prev = existing.get(path_str)
                if prev is not None and prev[0] == digest:
                    skipped += 1
                    total_chunks += prev[1]
                    continue

                text = _extract_text(candidate)
                chunks = _chunk_text(text)
                conn.execute("DELETE FROM rag_chunks WHERE path = ?", (path_str,))
                for idx, chunk in enumerate(chunks):
                    conn.execute(
                        "INSERT INTO rag_chunks (path, chunk_index, content) VALUES (?, ?, ?)",
                        (path_str, idx, chunk),
                    )
                conn.execute(
                    """
                    INSERT INTO rag_files (path, sha256, chunk_count, indexed_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(path) DO UPDATE SET
                        sha256 = excluded.sha256,
                        chunk_count = excluded.chunk_count,
                        indexed_at = excluded.indexed_at
                    """,
                    (path_str, digest, len(chunks), now),
                )
                indexed += 1
                total_chunks += len(chunks)

            conn.commit()

        return IndexStats(
            root=str(root),
            indexed_files=indexed,
            skipped_unchanged=skipped,
            blocked_files=blocked,
            total_chunks=total_chunks,
        )

    def search(self, query: str, limit: int = 5) -> list[RagHit]:
        """Search indexed local files using SQLite FTS5 BM25 ranking."""
        tokens = re.findall(r"[A-Za-z0-9_]+", query)
        if not tokens:
            return []
        fts_expr = " OR ".join(tokens[:12])
        with connect_sqlite(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT c.path, c.chunk_index, c.content
                FROM rag_chunks_fts f
                JOIN rag_chunks c ON c.id = f.rowid
                WHERE rag_chunks_fts MATCH ?
                ORDER BY bm25(rag_chunks_fts)
                LIMIT ?
                """,
                (fts_expr, limit),
            ).fetchall()
        return [
            RagHit(path=str(r[0]), chunk_index=int(r[1]), content=str(r[2]))
            for r in rows
        ]
