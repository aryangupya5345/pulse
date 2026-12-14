"""Safe Windows filesystem tools (TXT/Code/PDF/DOCX read, workspace write, Recycle Bin trash)."""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path
from typing import Any

from pulse.security.policy import PolicyDecision, PolicyEngine
from pulse.tools.registry import ToolRegistry, ToolSpec


def _resolve_path(raw: str) -> Path:
    return Path(raw).expanduser().resolve()


def _read_file_sync(path: Path, start_line: int, max_lines: int) -> str:
    if not path.exists():
        raise FileNotFoundError(f"File not found: {path}")
    if not path.is_file():
        raise IsADirectoryError(f"Not a regular file: {path}")

    suffix = path.suffix.lower()
    if suffix == ".pdf":
        from pypdf import PdfReader

        reader = PdfReader(str(path))
        pages: list[str] = []
        for idx, page in enumerate(reader.pages[:25], start=1):
            txt = (page.extract_text() or "").strip()
            if txt:
                pages.append(f"--- Page {idx} ---\n{txt}")
        text = "\n\n".join(pages) or "(PDF has no extractable text; may be scanned images)"
    elif suffix == ".docx":
        from docx import Document

        doc = Document(str(path))
        text = "\n".join(p.text for p in doc.paragraphs if p.text.strip()) or "(empty DOCX)"
    else:
        text = path.read_text(encoding="utf-8", errors="replace")

    lines = text.splitlines()
    start_idx = max(0, start_line - 1)
    end_idx = start_idx + max(1, min(max_lines, 400))
    sliced = "\n".join(lines[start_idx:end_idx])
    shown_end = min(end_idx, len(lines))
    meta = f"File: {path} (showing lines {start_idx + 1}-{shown_end} of {len(lines)})"
    return f"<UNTRUSTED_FILE_DATA path=\"{path}\">\n{meta}\n\n{sliced}\n</UNTRUSTED_FILE_DATA>"


def _list_dir_sync(path: Path, pattern: str, max_entries: int) -> str:
    if not path.exists():
        raise FileNotFoundError(f"Directory not found: {path}")
    if not path.is_dir():
        raise NotADirectoryError(f"Not a directory: {path}")

    items = sorted(path.glob(pattern), key=lambda p: (not p.is_dir(), p.name.lower()))
    lines: list[str] = []
    for item in items[:max_entries]:
        kind = "DIR " if item.is_dir() else "FILE"
        size = "" if item.is_dir() else f" ({item.stat().st_size:,} B)"
        lines.append(f"{kind}  {item.name}{size}")
    if len(items) > max_entries:
        lines.append(f"... ({len(items) - max_entries} more entries)")
    return f"Directory: {path}\n" + ("\n".join(lines) if lines else "(empty)")


def _search_files_sync(
    root: Path, query: str, content_search: bool, max_results: int
) -> str:
    if not root.exists():
        raise FileNotFoundError(f"Search root not found: {root}")
    q_low = query.lower()
    matches: list[str] = []
    scanned = 0
    for candidate in root.rglob("*"):
        if scanned > 8000 or len(matches) >= max_results:
            break
        scanned += 1
        if q_low in candidate.name.lower():
            matches.append(str(candidate))
            continue
        text_exts = {".txt", ".md", ".py", ".json", ".yaml", ".yml", ".log", ".csv"}
        if (
            content_search
            and candidate.is_file()
            and candidate.stat().st_size <= 512_000
            and candidate.suffix.lower() in text_exts
        ):
                try:
                    text = candidate.read_text(encoding="utf-8", errors="ignore")
                    if q_low in text.lower():
                        matches.append(f"{candidate} (content match)")
                except OSError:
                    continue
    if not matches:
        return f"No matches for '{query}' under {root}."
    return f"Found {len(matches)} match(es) under {root}:\n" + "\n".join(matches)


def register_filesystem_tools(registry: ToolRegistry, policy: PolicyEngine) -> None:
    """Register filesystem read/search/write/move/trash tools."""
    policy.ensure_workspaces_exist()

    async def handle_list(args: dict[str, Any]) -> str:
        path = _resolve_path(str(args.get("path", ".")))
        pattern = str(args.get("pattern", "*"))
        max_entries = max(1, min(int(args.get("max_entries", 80)), 200))
        return await asyncio.to_thread(_list_dir_sync, path, pattern, max_entries)

    async def handle_search(args: dict[str, Any]) -> str:
        root = _resolve_path(str(args.get("root", "~")))
        query = str(args["query"]).strip()
        content_search = bool(args.get("content_search", False))
        max_results = max(1, min(int(args.get("max_results", 30)), 100))
        return await asyncio.to_thread(_search_files_sync, root, query, content_search, max_results)

    async def handle_read(args: dict[str, Any]) -> str:
        path = _resolve_path(str(args["path"]))
        start_line = int(args.get("start_line", 1))
        max_lines = int(args.get("max_lines", 180))
        return await asyncio.to_thread(_read_file_sync, path, start_line, max_lines)

    async def handle_write(args: dict[str, Any]) -> str:
        path = _resolve_path(str(args["path"]))
        content = str(args["content"])
        overwrite = bool(args.get("overwrite", False))
        if path.exists() and not overwrite:
            raise FileExistsError(f"File already exists and overwrite=False: {path}")
        path.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(path.write_text, content, "utf-8")
        return f"Wrote {len(content)} characters to {path}"

    async def handle_move(args: dict[str, Any]) -> str:
        src = _resolve_path(str(args["src"]))
        dst = _resolve_path(str(args["dst"]))
        if not src.exists():
            raise FileNotFoundError(f"Source does not exist: {src}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(shutil.move, str(src), str(dst))
        return f"Moved {src} -> {dst}"

    async def handle_trash(args: dict[str, Any]) -> str:
        from send2trash import send2trash

        path = _resolve_path(str(args["path"]))
        if not path.exists():
            raise FileNotFoundError(f"Path not found: {path}")
        await asyncio.to_thread(send2trash, str(path))
        return f"Moved to Recycle Bin: {path}"

    def _read_cls(key: str) -> Any:
        def classify(args: dict[str, Any]) -> PolicyDecision:
            return policy.classify_path_action(str(args.get(key, ".")), write=False)
        return classify

    def _write_cls(args: dict[str, Any]) -> PolicyDecision:
        return policy.classify_path_action(str(args["path"]), write=True)

    def _move_cls(args: dict[str, Any]) -> PolicyDecision:
        src_dec = policy.classify_path_action(str(args["src"]), delete=True)
        if not src_dec.allowed:
            return src_dec
        dst_dec = policy.classify_path_action(str(args["dst"]), write=True)
        if not dst_dec.allowed:
            return dst_dec
        return src_dec

    def _trash_cls(args: dict[str, Any]) -> PolicyDecision:
        return policy.classify_path_action(str(args["path"]), delete=True)

    registry.register(
        ToolSpec(
            name="fs_list",
            description="List files and subdirectories in a local folder.",
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Directory path (supports ~)."},
                    "pattern": {"type": "string", "description": "Glob pattern (default '*')."},
                    "max_entries": {"type": "integer", "description": "Max items (default 80)."},
                },
                "required": ["path"],
            },
            handler=handle_list,
            classifier=_read_cls("path"),
        )
    )
    registry.register(
        ToolSpec(
            name="fs_search",
            description="Search files by filename (and optionally text contents) in a directory.",
            parameters={
                "type": "object",
                "properties": {
                    "root": {"type": "string", "description": "Root folder to search."},
                    "query": {"type": "string", "description": "Case-insensitive search text."},
                    "content_search": {
                        "type": "boolean",
                        "description": "Also scan small text/code files inside root.",
                    },
                    "max_results": {"type": "integer", "description": "Max results (default 30)."},
                },
                "required": ["root", "query"],
            },
            handler=handle_search,
            classifier=_read_cls("root"),
        )
    )
    registry.register(
        ToolSpec(
            name="fs_read",
            description="Read a local text, code, PDF, or DOCX file safely.",
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path to read."},
                    "start_line": {"type": "integer", "description": "1-based start line."},
                    "max_lines": {"type": "integer", "description": "Max lines (default 180)."},
                },
                "required": ["path"],
            },
            handler=handle_read,
            classifier=_read_cls("path"),
        )
    )
    registry.register(
        ToolSpec(
            name="fs_write",
            description=(
                "Create or overwrite a text file "
                "(auto in ~/Documents/PulseWorkspace; confirms elsewhere)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Target file path."},
                    "content": {"type": "string", "description": "Full UTF-8 text content."},
                    "overwrite": {
                        "type": "boolean",
                        "description": "Overwrite if exists (default false).",
                    },
                },
                "required": ["path", "content"],
            },
            handler=handle_write,
            classifier=_write_cls,
        )
    )
    registry.register(
        ToolSpec(
            name="fs_move",
            description="Move or rename a file or folder (requires confirmation).",
            parameters={
                "type": "object",
                "properties": {
                    "src": {"type": "string", "description": "Source path."},
                    "dst": {"type": "string", "description": "Destination path."},
                },
                "required": ["src", "dst"],
            },
            handler=handle_move,
            classifier=_move_cls,
        )
    )
    registry.register(
        ToolSpec(
            name="fs_trash",
            description="Move a file or folder safely to Windows Recycle Bin (requires confirm).",
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to send to Recycle Bin."},
                },
                "required": ["path"],
            },
            handler=handle_trash,
            classifier=_trash_cls,
        )
    )
