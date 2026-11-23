"""Layer 6 - Memory & Index. FORGE.md hierarchy, tree-sitter symbols, embeddings."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol


@dataclass(frozen=True)
class SymbolHit:
    name: str
    kind: str                      # function | class | method | variable
    path: str
    line: int
    relation: Literal["definition", "reference"]


class ProjectMemory(Protocol):
    def load(self, cwd: str) -> str:
        """Concatenate ~/.forge/FORGE.md -> <repo>/FORGE.md -> <subdir>/FORGE.md."""

    def remember(self, note: str, scope: Literal["user", "project", "local"]) -> None:
        """/remember command."""


class CodeIndex(Protocol):
    def build(self, root: str) -> None: ...
    def update(self, changed_paths: list[str]) -> None:
        """Incremental re-index on file change (FR-09)."""
    def where_defined(self, symbol: str) -> list[SymbolHit]: ...
    def where_used(self, symbol: str) -> list[SymbolHit]: ...
    def semantic_search(self, query: str, k: int = 10) -> list[SymbolHit]: ...
