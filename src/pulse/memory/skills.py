"""Hot-reloadable Markdown/YAML skills loader with mtime caching and trigger matching."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, Field

from pulse.config import find_project_root


class SkillDoc(BaseModel):
    """Parsed SKILL.md playbook."""

    name: str
    description: str = ""
    triggers: list[str] = Field(default_factory=list)
    body: str
    path: str


def _parse_skill_file(path: Path) -> SkillDoc | None:
    raw = path.read_text(encoding="utf-8", errors="ignore").strip()
    if not raw:
        return None
    name = path.parent.name
    desc = ""
    triggers: list[str] = []
    body = raw

    if raw.startswith("---"):
        parts = raw.split("---", 2)
        if len(parts) == 3:
            meta = yaml.safe_load(parts[1]) or {}
            if isinstance(meta, dict):
                name = str(meta.get("name", name))
                desc = str(meta.get("description", ""))
                raw_tr = meta.get("triggers", [])
                if isinstance(raw_tr, list):
                    triggers = [str(t).lower() for t in raw_tr]
            body = parts[2].strip()

    return SkillDoc(name=name, description=desc, triggers=triggers, body=body, path=str(path))


class SkillsLoader:
    """Discovers skills/*/SKILL.md with mtime-based caching (hot-reloads automatically)."""

    def __init__(self, skills_dir: Path | None = None) -> None:
        self.skills_dir = skills_dir or (find_project_root() / "skills")
        self._cache_sig: tuple[tuple[str, int], ...] | None = None
        self._cache_docs: list[SkillDoc] = []

    def list_skills(self) -> list[SkillDoc]:
        """Load all SKILL.md playbooks, returning cached docs when unchanged on disk."""
        if not self.skills_dir.exists():
            self._cache_sig = ()
            self._cache_docs = []
            return []

        skill_files = sorted(self.skills_dir.glob("*/SKILL.md"))
        sig = tuple((str(p), p.stat().st_mtime_ns) for p in skill_files)
        if sig == self._cache_sig:
            return list(self._cache_docs)

        found: list[SkillDoc] = []
        for skill_file in skill_files:
            doc = _parse_skill_file(skill_file)
            if doc is not None:
                found.append(doc)
        self._cache_sig = sig
        self._cache_docs = found
        return list(found)

    def match_for_query(self, query: str, max_skills: int = 2) -> list[SkillDoc]:
        """Return up to max_skills whose trigger phrases appear in query."""
        low = query.lower()
        scored: list[tuple[int, SkillDoc]] = []
        for skill in self.list_skills():
            hits = sum(1 for tr in skill.triggers if tr and tr in low)
            if hits > 0:
                scored.append((hits, skill))
        scored.sort(key=lambda item: item[0], reverse=True)
        return [doc for _, doc in scored[:max_skills]]
