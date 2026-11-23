"""Layer 8 - State & Telemetry. Checkpoints, session store, OpenTelemetry, cost meter."""
from __future__ import annotations

from typing import Any, Protocol

from forge.core.types import Message, Usage


class CheckpointStore(Protocol):
    def snapshot(self, turn: int, path: str, before: bytes | None) -> None:
        """Called BEFORE every file write; content-addressed blob store (FR-10)."""

    def rewind(self, turn: int) -> list[str]:
        """Restore every file changed after `turn`; return restored paths."""


class SessionStore(Protocol):
    """Append-only JSONL with fsync + atomic rename for metadata -> survives kill -9."""

    def append(self, record: dict[str, Any]) -> None: ...
    def load(self, session_id: str) -> list[Message]: ...
    def latest_session(self, cwd: str) -> str | None: ...


class CostMeter(Protocol):
    def record(self, model: str, usage: Usage) -> None: ...
    @property
    def total(self) -> Usage: ...
    def over_budget(self, cap_usd: float) -> bool: ...
