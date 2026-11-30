"""Layer 8 - Recorder: the one object the rest of FORGE talks to for durable state (FR-10).

It combines the session log (session_store.py) and file checkpoints (checkpoints.py), and adds:

* Bash change capture - a file tool knows which file it changes, but `sed -i` or a code
  generator run through Bash does not say what it touched. In a git repo we snapshot the
  working tree before and after each non-read-only Bash command, using a *separate* git index
  (`.forge/checkpoints/index`), so the user's own staging area is never touched. The two tree
  ids are diffed and each changed file is recorded like any other edit, so /rewind can undo it.

* rewind(turn) - restores files AND truncates the conversation to just before user turn N.
"""
from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from forge.core.types import Message
from forge.state.checkpoints import CheckpointStore, sha
from forge.state.session_store import LoadedSession, SessionStore


@dataclass
class WriteToken:
    op_id: str
    path: Path
    before: str
    after: str


class GitTreeSnapshot:
    """Working-tree snapshots via a private git index. No-op outside a git repo."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.index = root / ".forge" / "checkpoints" / "index"
        self.enabled = (root / ".git").exists()

    def _git(self, *args: str, input_: bytes | None = None) -> bytes:
        env = {**os.environ, "GIT_INDEX_FILE": str(self.index)}
        r = subprocess.run(["git", *args], cwd=self.root, env=env, input=input_,
                           capture_output=True, timeout=60)
        if r.returncode != 0:
            raise RuntimeError(r.stderr.decode("utf-8", "replace"))
        return r.stdout

    def tree(self) -> str | None:
        if not self.enabled:
            return None
        try:
            # Add everything (stat-cached: fast after the first time), then drop FORGE's own
            # folder. A ':(exclude).forge' pathspec would fail when .forge/ is git-ignored.
            self._git("add", "-A")
            self._git("rm", "-r", "-q", "--cached", "--ignore-unmatch", ".forge")
            return self._git("write-tree").decode().strip()
        except (RuntimeError, OSError, subprocess.SubprocessError):
            return None

    def changes(self, a: str, b: str) -> list[tuple[str, str | None, str | None]]:
        """[(path, old git blob or None, new git blob or None)]"""
        out = self._git("diff-tree", "-r", "-z", "--no-renames", a, b).split(b"\0")
        result = []
        for meta, path in zip(out[0::2], out[1::2], strict=False):
            if not meta:
                continue
            _, _, old, new, _ = meta.decode().lstrip(":").split(" ")
            zero = "0" * len(old)
            result.append((path.decode(), None if old == zero else old, None if new == zero else new))
        return result

    def blob(self, oid: str, path: str) -> bytes:
        """File content as it looks ON DISK: `--filters` applies the repo's line-ending
        (core.autocrlf / .gitattributes) conversion, so on Windows we get CRLF back, not
        git's internal LF form."""
        return self._git("cat-file", "--filters", f"--path={path}", oid)


class Recorder:
    def __init__(self, root: Path, session_id: str | None = None) -> None:
        self.root = root.resolve()
        self.store = SessionStore(self.root, session_id)
        self.checkpoints = CheckpointStore(self.root, self.store)
        self.git = GitTreeSnapshot(self.root)
        self.files: list[dict[str, Any]] = []   # completed file records, for rewind
        self.turn_history_len: dict[int, int] = {}  # turn -> history length before that turn

    @property
    def session_id(self) -> str:
        return self.store.session_id

    @property
    def turn(self) -> int:
        return self.checkpoints.turn

    # ---- conversation ----------------------------------------------------------------------
    def start(self, meta: dict[str, Any]) -> None:
        self.store.append({"type": "meta", **meta})

    def new_turn(self, history_len: int) -> None:
        self.checkpoints.turn += 1
        self.turn_history_len[self.checkpoints.turn] = history_len

    def log_message(self, m: Message) -> None:
        self.store.log_message(m)

    def log_replace(self, history: list[Message], reason: str) -> None:
        self.store.log_replace(history, reason)

    def log(self, record: dict[str, Any]) -> None:
        self.store.append(record)

    # ---- file tools ------------------------------------------------------------------------
    def before_write(self, path: Path, new_data: bytes) -> WriteToken:
        before = sha(path.read_bytes() if path.exists() else None)
        op = self.checkpoints.begin(path, new_data)
        return WriteToken(op, path, before, sha(new_data))

    def after_write(self, t: WriteToken) -> None:
        self.checkpoints.commit(t.op_id, t.path, t.before, t.after)
        self.files.append({"path": self.checkpoints._rel(t.path), "before": t.before,
                           "after": t.after, "turn": self.turn})

    # ---- bash ------------------------------------------------------------------------------
    def before_shell(self) -> str | None:
        return self.git.tree()

    def after_shell(self, before_tree: str | None) -> list[str]:
        if not before_tree:
            return []
        after_tree = self.git.tree()
        if not after_tree or after_tree == before_tree:
            return []
        changed = []
        for path, old, new in self.git.changes(before_tree, after_tree):
            before = self.checkpoints.put_blob(self.git.blob(old, path) if old else None)
            on_disk = self.root / path
            # "after" is taken from disk: the exact bytes the command wrote
            after = self.checkpoints.put_blob(on_disk.read_bytes() if new and on_disk.exists() else None)
            rec = {"path": path, "before": before, "after": after, "turn": self.turn}
            self.store.append({"type": "file", "op_id": f"sh-{after[:8]}", "via": "bash", **rec})
            self.files.append(rec)
            changed.append(path)
        return changed

    # ---- rewind / resume -------------------------------------------------------------------
    def turns(self) -> list[int]:
        return sorted(self.turn_history_len)

    def rewind(self, to_turn: int, history: list[Message]) -> tuple[list[Message], list[str]]:
        """State as it was just before user turn `to_turn` was sent."""
        if to_turn not in self.turn_history_len:
            raise ValueError(f"no turn {to_turn}; turns are {self.turns()}")
        restored = self.checkpoints.rewind_files(self.files, to_turn)
        keep = self.turn_history_len[to_turn]
        self.files = [f for f in self.files if f["turn"] < to_turn]
        for t in [t for t in self.turn_history_len if t >= to_turn]:
            del self.turn_history_len[t]
        self.checkpoints.turn = to_turn - 1
        self.store.append({"type": "rewind", "to_turn": to_turn, "history_len": keep, "restored": restored})
        return history[:keep], restored

    def load(self) -> tuple[LoadedSession, list[str]]:
        """Read this session's log back (for --resume) and settle half-finished writes."""
        loaded = self.store.load()
        kept, notes = self.checkpoints.recover(loaded.pending)
        keys = ("path", "before", "after", "turn")
        self.files = [{k: f[k] for k in keys} for f in loaded.files + kept]
        # rebuild turn -> history length from the user messages in history
        self.turn_history_len = {}
        n = 0
        for i, m in enumerate(loaded.history):
            if m.role == "user" and not m.content.startswith("<session_summary>"):
                n += 1
                self.turn_history_len[n] = i
        self.checkpoints.turn = loaded.turn
        return loaded, notes
