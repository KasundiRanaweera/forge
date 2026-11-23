"""Layer 5 - Context Engine. Token accounting, compaction, prompt-cache layout."""
from __future__ import annotations

from typing import Protocol

from forge.core.types import Message


class TokenCounter(Protocol):
    def count(self, messages: list[Message], model: str) -> int:
        """Exact per-provider count (FR-08)."""


class Compactor(Protocol):
    def should_compact(self, used: int, window: int) -> bool:
        """Default threshold 0.80 * window."""

    async def compact(self, messages: list[Message]) -> list[Message]:
        """Summarise history, always preserving goal, plan, decisions, unresolved errors."""


class PromptBuilder(Protocol):
    def build(self, history: list[Message]) -> list[Message]:
        """Order: [static system + tools] -> [FORGE.md memory] -> [compacted summary] -> [recent turns].
        Stable prefix first so provider prompt caching reaches >= 60% hits."""
