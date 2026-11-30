"""Layer 8 - File checkpoints, /rewind and crash recovery (FR-10, ADR-004).

Every file change made by a FORGE tool goes through two steps:

  1. `begin(path, new_bytes)`  BEFORE the write:
       - store the old bytes and the new bytes as content-addressed blobs (sha256 file names)
       - append a `file_pending` record {op_id, path, before, after, turn} and fsync it
  2. `commit(op_id)`           AFTER the write succeeded:
       - append a `file` record with the same op_id

So at any crash point the log tells us exactly what was about to happen and what the file
should contain. On `forge --resume`, `recover()` looks at each pending op:
  - disk == after   -> the write happened; record it, so nothing is lost
  - disk == before  -> the write never happened; nothing to do
  - anything else   -> someone else changed the file; leave it alone and report it

`rewind(turn)` puts every file changed in turn >= `turn` back to how it was before that turn.
"""
from __future__ import annotations

import hashlib
import uuid
from pathlib import Path
from typing import Any

from forge.state.session_store import SessionStore
from forge.tools.fsutil import atomic_write

ABSENT = "absent"  # sha used when the file did not exist


def sha(data: bytes | None) -> str:
    return ABSENT if data is None else hashlib.sha256(data).hexdigest()


class CheckpointStore:
    def __init__(self, root: Path, store: SessionStore) -> None:
        self.root = root
        self.store = store
        self.blobs = root / ".forge" / "checkpoints" / "blobs"
        self.blobs.mkdir(parents=True, exist_ok=True)
        self.turn = 0  # set by the loop: number of the current user turn

    # ---- blobs -----------------------------------------------------------------------------
    def put_blob(self, data: bytes | None) -> str:
        digest = sha(data)
        if data is not None:
            p = self.blobs / digest
            if not p.exists():
                atomic_write(p, data)
        return digest

    def get_blob(self, digest: str) -> bytes | None:
        return None if digest == ABSENT else (self.blobs / digest).read_bytes()

    # ---- recording -------------------------------------------------------------------------
    def _rel(self, path: Path) -> str:
        try:
            return path.resolve().relative_to(self.root.resolve()).as_posix()
        except ValueError:
            return str(path)

    def begin(self, path: Path, new_data: bytes) -> str:
        before = path.read_bytes() if path.exists() else None
        op_id = uuid.uuid4().hex[:12]
        self.store.append({"type": "file_pending", "op_id": op_id, "path": self._rel(path),
                           "before": self.put_blob(before), "after": self.put_blob(new_data),
                           "turn": self.turn})
        return op_id

    def commit(self, op_id: str, path: Path, before: str, after: str) -> None:
        self.store.append({"type": "file", "op_id": op_id, "path": self._rel(path),
                           "before": before, "after": after, "turn": self.turn})

    # ---- restore ---------------------------------------------------------------------------
    def _restore(self, rel: str, digest: str) -> None:
        p = self.root / rel
        data = self.get_blob(digest)
        if data is None:
            if p.exists():
                p.unlink()
        else:
            atomic_write(p, data)

    def rewind_files(self, files: list[dict[str, Any]], to_turn: int) -> list[str]:
        """Restore each file changed in turn >= to_turn to its state before its first such change."""
        first_before: dict[str, str] = {}
        for f in files:
            if f["turn"] >= to_turn and f["path"] not in first_before:
                first_before[f["path"]] = f["before"]
        for rel, before in first_before.items():
            self._restore(rel, before)
        return sorted(first_before)

    def recover(self, pending: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
        """Settle writes that were in flight when the process died.
        Returns (pending records that DID complete, human-readable notes)."""
        kept: list[dict[str, Any]] = []
        notes = []
        for p in pending:
            path = self.root / p["path"]
            now = sha(path.read_bytes() if path.exists() else None)
            if now == p["after"]:
                self.commit(p["op_id"], path, p["before"], p["after"])
                kept.append(p)
                notes.append(f"{p['path']}: edit had completed before the crash; kept")
            elif now == p["before"]:
                notes.append(f"{p['path']}: edit had not started before the crash; unchanged")
            else:
                notes.append(f"{p['path']}: changed outside FORGE since the crash; left as is")
        return kept, notes
