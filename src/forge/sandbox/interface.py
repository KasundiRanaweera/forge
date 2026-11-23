"""Layer 7 - Execution Sandbox. Rootless container, persistent shell, worktrees."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass
class ShellResult:
    stdout: str
    stderr: str
    exit_code: int
    timed_out: bool = False
    cwd: str = ""


class PersistentShell(Protocol):
    """One long-lived shell; cwd and env survive across Bash calls (FR-02)."""

    async def run(self, command: str, timeout_s: float = 120.0) -> ShellResult: ...
    async def run_background(self, command: str) -> str:
        """Returns a job id; output readable later."""
    async def interrupt(self) -> None:
        """Send SIGINT to the foreground job, keep the shell alive and consistent."""
    async def close(self) -> None: ...


class Sandbox(Protocol):
    in_container: bool  # bypass mode is refused unless True (FR-04)
    egress_allowlist: list[str]

    def shell(self) -> PersistentShell: ...


class WorktreeManager(Protocol):
    def create(self, branch: str) -> str:
        """`git worktree add` -> path. One per parallel Implementer (FR-07)."""
    def merge(self, branches: list[str]) -> list[str]:
        """Merge into the session branch; return list of files with unresolved conflicts."""
    def remove(self, path: str) -> None: ...
