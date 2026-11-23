"""Layer 1 - Interface. Streaming TUI REPL, headless `-p` mode, JSON-RPC for IDEs."""
from __future__ import annotations

from enum import IntEnum
from typing import Any, Protocol


class ExitCode(IntEnum):
    """FR-14: defined exit codes for headless / CI runs."""
    SUCCESS = 0            # goal met, verification green
    VERIFICATION_FAILED = 1  # ran to completion but checks still red
    USAGE_ERROR = 2        # bad CLI args / config
    BUDGET_EXCEEDED = 3    # turn, token or dollar cap hit
    PERMISSION_DENIED = 4  # needed an action that policy denied (headless can't ask)
    PROVIDER_ERROR = 5     # all providers failed after retries + failover
    INTERRUPTED = 130      # SIGINT / Esc


class Frontend(Protocol):
    """Anything that can display agent events and ask the user questions."""

    def emit(self, event: dict[str, Any]) -> None:
        """Render one streamed event (text delta, tool start/end, todo update, cost)."""

    def ask_permission(self, tool: str, summary: str) -> bool:
        """Ask the user to approve one action. Headless frontends return False."""

    def review_plan(self, plan: str) -> tuple[str, str]:
        """Return ("approve"|"edit"|"reject", possibly-edited plan) - FR-05."""
