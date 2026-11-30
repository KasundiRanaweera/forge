"""Layer 4 - Policy Engine. Permission modes, rules, hooks, shell-AST analysis."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, Protocol

from forge.core.types import Decision, PermissionMode

Scope = Literal["user", "project", "local"]


@dataclass(frozen=True)
class Rule:
    """e.g. Rule(DENY, "Bash", "git push:*", "project") or Rule(ALLOW, "Edit", "src/**", "local")."""
    decision: Decision
    tool: str
    pattern: str | None
    scope: Scope


@dataclass
class Verdict:
    decision: Decision
    reason: str
    matched_rule: Rule | None = None


class Policy(Protocol):
    mode: PermissionMode

    def check(self, tool: str, args: dict[str, Any]) -> Verdict:
        """Deny always wins. Bash commands are split via shell AST; every sub-command is judged."""

    def set_mode(self, mode: PermissionMode) -> None: ...

    def allow_for_session(self, tool: str, args: dict[str, Any]) -> None: ...


class HookRunner(Protocol):
    async def fire(self, event: str, payload: dict[str, Any]) -> tuple[bool, str]:
        """Run configured hooks with JSON on stdin. Returns (blocked, feedback). Exit 2 = block."""
