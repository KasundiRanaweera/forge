"""Layer 2 - Orchestrator. Agent loop, planner, subagent scheduler (CrewAI Flows)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from forge.core.types import Limits, Usage


@dataclass
class RunResult:
    success: bool
    summary: str
    evidence: list[str] = field(default_factory=list)  # FR-13: quoted command output
    diff_summary: str = ""
    usage: Usage = field(default_factory=Usage)
    stop_reason: str = ""  # "done" | "budget" | "interrupted" | "error"


@dataclass
class SubagentSpec:
    """Parsed from .forge/agents/<name>.md (FR-06)."""
    name: str
    description: str
    model: str
    tools: list[str]
    prompt: str
    writes: bool = False  # True -> gets its own git worktree (FR-07)


class AgentLoop(Protocol):
    async def run(self, goal: str, limits: Limits) -> RunResult: ...
    def interrupt(self) -> None:
        """Esc: stop mid-stream or mid-tool, leave shell + files consistent (FR-01)."""


class SubagentScheduler(Protocol):
    async def run_many(self, tasks: list[tuple[SubagentSpec, str]], max_parallel: int) -> list[str]:
        """Run subagents in isolated contexts; return only their summaries."""
