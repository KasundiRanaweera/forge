"""Layer 1 - Interface. Streaming TUI REPL, headless `-p` mode, JSON-RPC for IDEs."""
from __future__ import annotations

from enum import IntEnum
from typing import Any, Literal, Protocol


class ExitCode(IntEnum):
    """FR-14: defined exit codes for headless / CI runs."""
    SUCCESS = 0              # goal met
    VERIFICATION_FAILED = 1  # ran to completion but did not succeed (checks red, plan rejected)
    USAGE_ERROR = 2          # bad CLI args / config / missing API key
    BUDGET_EXCEEDED = 3      # turn, token or dollar cap hit
    PERMISSION_DENIED = 4    # needed an action that policy denied (headless can't ask)
    PROVIDER_ERROR = 5       # model provider failed
    INTERRUPTED = 130        # SIGINT / Esc


PermissionReply = Literal["yes", "always", "no"]


class Frontend(Protocol):
    """Anything that can display agent events and ask the user questions."""

    def emit(self, event: dict[str, Any]) -> None:
        """Render one streamed event (text delta, tool start/end, todos, usage, done)."""

    async def ask_permission(self, tool: str, reason: str, args: dict[str, Any]) -> PermissionReply:
        """Ask the user to approve one action. Headless frontends always answer "no"."""

    async def review_plan(self, plan: str) -> tuple[str, str]:
        """Return ("approve"|"edit"|"reject", edited plan or feedback) - FR-05."""
