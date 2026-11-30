"""Per-session state shared by the loop and the tools."""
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
    plan: Any = None              # orchestrator.plan.PlanController when plan mode is available
    stop_requested: str = ""      # set when the loop should end after this turn (e.g. plan rejected)
    write_listeners: list[Callable[[Path], None]] = field(default_factory=list)

    def set_todos(self, todos: list[dict[str, str]]) -> None:
        self.todos = [dict(t) for t in todos]
        self.emit({"type": "todos", "todos": self.todos})

    def before_write(self, path: Path) -> None:
        """Called by every file tool just before it writes; checkpoints hook in here (FR-10)."""
        for fn in self.write_listeners:
            fn(path)
