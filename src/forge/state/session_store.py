"""Layer 8 - Session log (FR-10, ADR-004).

One append-only JSONL file per session: `.forge/sessions/<id>.jsonl`. Every record is one line,
written with a single write() and then fsync'ed, so after a crash (even `kill -9`) the file
holds every complete record plus, at worst, one torn last line, which `load` simply skips.

Record types
  meta        session started (root, model, mode)
  message     one history message (user / assistant / tool)
  replace     history replaced in one go (after compaction)
  file        a file change: path, before_sha, after_sha, turn   (see checkpoints.py)
  todos/mode  latest to-do list / permission mode
  rewind      user rewound to before turn N
"""
from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from forge.core.serialize import message_from_dict, message_to_dict
from forge.core.types import Message


def new_session_id() -> str:
    return time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]


@dataclass
class LoadedSession:
    session_id: str
    history: list[Message] = field(default_factory=list)
    files: list[dict[str, Any]] = field(default_factory=list)      # completed file records
    pending: list[dict[str, Any]] = field(default_factory=list)    # file writes not confirmed
    todos: list[dict[str, str]] = field(default_factory=list)
    mode: str | None = None
    turn: int = 0                  # number of user messages so far
    torn_lines: int = 0


class SessionStore:
    def __init__(self, root: Path, session_id: str | None = None) -> None:
        self.dir = root / ".forge" / "sessions"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.session_id = session_id or new_session_id()
        self.path = self.dir / f"{self.session_id}.jsonl"

    # ---- writing ---------------------------------------------------------------------------
    def append(self, record: dict[str, Any]) -> None:
        line = (json.dumps(record, ensure_ascii=False, default=str) + "\n").encode("utf-8")
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0), 0o600)
        try:
            os.write(fd, line)   # one write -> the line is never interleaved
            os.fsync(fd)         # durable before we report the action as done
        finally:
            os.close(fd)

    def log_message(self, m: Message) -> None:
        self.append({"type": "message", "m": message_to_dict(m)})

    def log_replace(self, history: list[Message], reason: str) -> None:
        self.append({"type": "replace", "reason": reason, "history": [message_to_dict(m) for m in history]})

    # ---- reading ---------------------------------------------------------------------------
    @staticmethod
    def read_records(path: Path) -> tuple[list[dict[str, Any]], int]:
        records, torn = [], 0
        with open(path, "rb") as f:
            for raw in f:
                try:
                    records.append(json.loads(raw.decode("utf-8")))
                except (json.JSONDecodeError, UnicodeDecodeError):
                    torn += 1  # half-written last line after a crash
        return records, torn

    def load(self) -> LoadedSession:
        records, torn = self.read_records(self.path)
        return replay(self.session_id, records, torn)

    @staticmethod
    def latest(root: Path) -> str | None:
        d = root / ".forge" / "sessions"
        files = sorted(d.glob("*.jsonl"), key=lambda p: p.stat().st_mtime) if d.exists() else []
        return files[-1].stem if files else None

    @staticmethod
    def list_sessions(root: Path) -> list[str]:
        d = root / ".forge" / "sessions"
        return sorted(p.stem for p in d.glob("*.jsonl")) if d.exists() else []


def replay(session_id: str, records: list[dict[str, Any]], torn: int = 0) -> LoadedSession:
    """Rebuild session state by applying the records in order."""
    s = LoadedSession(session_id, torn_lines=torn)
    for r in records:
        t = r.get("type")
        if t == "message":
            m = message_from_dict(r["m"])
            if m.role == "user" and not m.content.startswith("<session_summary>"):
                s.turn += 1
            s.history.append(m)
        elif t == "replace":
            s.history = [message_from_dict(d) for d in r["history"]]
        elif t == "file_pending":
            s.pending.append(r)
        elif t == "file":
            s.files.append(r)
            s.pending = [p for p in s.pending if p["op_id"] != r["op_id"]]
        elif t == "todos":
            s.todos = r["todos"]
        elif t == "mode":
            s.mode = r["mode"]
        elif t == "rewind":
            s.history = s.history[: r["history_len"]]
            s.turn = r["to_turn"] - 1
            s.files = [f for f in s.files if f["turn"] < r["to_turn"]]
    return s
