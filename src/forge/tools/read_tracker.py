"""FR-03 Stale-write protection.

Edit/Write refuse a file that the agent has not read this session, or one whose content
changed on disk since that read. Detection is by SHA-256 of the bytes, not mtime, so it works
even when an editor preserves timestamps or the clock is skewed.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

from forge.core.types import ToolError


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class ReadTracker:
    def __init__(self) -> None:
        self._hashes: dict[str, str] = {}

    @staticmethod
    def _key(path: Path) -> str:
        return str(path.resolve())

    def record(self, path: Path, data: bytes) -> None:
        """Call after a successful Read and after our own successful write."""
        self._hashes[self._key(path)] = sha256(data)

    def forget(self, path: Path) -> None:
        """After /rewind restores a file, the model must Read it again before editing."""
        self._hashes.pop(self._key(path), None)

    def has_read(self, path: Path) -> bool:
        return self._key(path) in self._hashes

    def check_write(self, path: Path) -> ToolError | None:
        """None if the write may go ahead, otherwise an error telling the model what to do."""
        if not path.exists():
            return None  # creating a new file needs no prior read
        key = self._key(path)
        if key not in self._hashes:
            return ToolError(
                code="NOT_READ",
                message=f"{path} exists but has not been read in this session.",
                hint=f"Call Read on {path} first, then retry this change.",
            )
        if sha256(path.read_bytes()) != self._hashes[key]:
            return ToolError(
                code="STALE_FILE",
                message=f"{path} changed on disk since you last read it.",
                hint="Read the file again to see its current content, then redo your change "
                     "against that content. Do not overwrite the other change.",
            )
        return None
