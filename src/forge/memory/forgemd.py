"""Layer 6 - Project memory: the FORGE.md hierarchy and /remember (FR-09).

Loaded in this order (general -> specific), and put into the system prompt:

  ~/.forge/FORGE.md          global: your personal preferences for every project
  <repo>/FORGE.md            repo: shared with the team (commit it)
  <repo>/FORGE.local.md      repo, private to you (git-ignored)
  <repo>/<sub>/FORGE.md      subdirectory notes on the way from the repo root to where you ran forge

Subdirectory FORGE.md files elsewhere in the repo are loaded lazily: the first time the agent
reads a file under that folder, the notes are attached to the Read result (`notes_for`).
"""
from __future__ import annotations

from pathlib import Path
from typing import Literal

from forge.tools.fsutil import atomic_write

Scope = Literal["user", "project", "local"]
MAX_CHARS = 20_000  # memory is in every prompt, so keep it bounded
REMEMBER_HEADER = "## Remembered"


class ProjectMemory:
    def __init__(self, root: Path, home: Path | None = None) -> None:
        self.root = root.resolve()
        self.home = home or Path.home()
        self._shown: set[Path] = set()

    def path_for(self, scope: Scope) -> Path:
        return {"user": self.home / ".forge" / "FORGE.md",
                "project": self.root / "FORGE.md",
                "local": self.root / "FORGE.local.md"}[scope]

    def files(self, cwd: Path | None = None) -> list[Path]:
        found = [self.path_for("user"), self.path_for("project"), self.path_for("local")]
        cwd = (cwd or self.root).resolve()
        try:
            parts = cwd.relative_to(self.root).parts
        except ValueError:
            parts = ()
        d = self.root
        for part in parts:
            d = d / part
            found.append(d / "FORGE.md")
        return [f for f in found if f.is_file()]

    def load(self, cwd: Path | None = None) -> str:
        chunks = []
        for f in self.files(cwd):
            self._shown.add(f.parent.resolve())
            label = "~/.forge/FORGE.md" if f.is_relative_to(self.home) and not f.is_relative_to(self.root) \
                else f.relative_to(self.root).as_posix()
            chunks.append(f"### {label}\n{f.read_text(encoding='utf-8', errors='replace').strip()}")
        text = "\n\n".join(chunks)
        return text if len(text) <= MAX_CHARS else text[:MAX_CHARS] + "\n[FORGE.md truncated]"

    def notes_for(self, file_path: Path) -> str:
        """Subdirectory FORGE.md files above `file_path` that the model hasn't seen yet."""
        try:
            rel = file_path.resolve().parent.relative_to(self.root)
        except ValueError:
            return ""
        out, d = [], self.root
        for part in rel.parts:
            d = d / part
            f = d / "FORGE.md"
            if f.is_file() and d.resolve() not in self._shown:
                self._shown.add(d.resolve())
                out.append(f"[Notes from {f.relative_to(self.root).as_posix()}]\n"
                           f"{f.read_text(encoding='utf-8', errors='replace').strip()[:4000]}")
        return "\n\n".join(out)

    def remember(self, note: str, scope: Scope = "project") -> Path:
        note = " ".join(note.split())
        if not note:
            raise ValueError("nothing to remember")
        path = self.path_for(scope)
        text = path.read_text(encoding="utf-8") if path.exists() else "# FORGE memory\n"
        if REMEMBER_HEADER not in text:
            text = text.rstrip() + f"\n\n{REMEMBER_HEADER}\n"
        text = text.rstrip() + f"\n- {note}\n"
        atomic_write(path, text.encode("utf-8"))
        return path
