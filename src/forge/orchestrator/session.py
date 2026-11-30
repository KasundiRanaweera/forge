"""Per-session state shared by the loop and the tools.

Tools never talk to the checkpoint store or the code index directly. They call
`before_write` / `after_write` (and Bash calls `before_shell` / `after_shell`) here, and the
session fans that out to whoever is listening: the Recorder (FR-10) and the code index (FR-09).
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from forge.tools.read_tracker import ReadTracker

EmitFn = Callable[[dict[str, Any]], None]


@dataclass
class Session:
    root: Path
    emit: EmitFn = lambda e: None
    read_tracker: ReadTracker = field(default_factory=ReadTracker)
    todos: list[dict[str, str]] = field(default_factory=list)
    plan: Any = None              # orchestrator.plan.PlanController
    recorder: Any = None          # state.recorder.Recorder (None in some unit tests)
    memory: Any = None            # memory.forgemd.ProjectMemory, for subfolder FORGE.md notes
    stop_requested: str = ""      # set when the loop should end after this turn
    write_listeners: list[Callable[[Path], None]] = field(default_factory=list)    # before a write
    change_listeners: list[Callable[[list[Path]], None]] = field(default_factory=list)  # after

    def set_todos(self, todos: list[dict[str, str]]) -> None:
        self.todos = [dict(t) for t in todos]
        self.emit({"type": "todos", "todos": self.todos})
        if self.recorder:
            self.recorder.log({"type": "todos", "todos": self.todos})

    # ---- file tools ------------------------------------------------------------------------
    def before_write(self, path: Path, data: bytes = b"") -> Any:
        for fn in self.write_listeners:
            fn(path)
        return self.recorder.before_write(path, data) if self.recorder else None

    def after_write(self, path: Path, token: Any) -> None:
        if self.recorder and token is not None:
            self.recorder.after_write(token)
        for fn in self.change_listeners:
            fn([path])

    # ---- bash ------------------------------------------------------------------------------
    def before_shell(self) -> Any:
        return self.recorder.before_shell() if self.recorder else None

    def after_shell(self, token: Any) -> list[str]:
        changed = self.recorder.after_shell(token) if self.recorder else []
        if changed:
            for fn in self.change_listeners:
                fn([self.root / p for p in changed])
        return changed
