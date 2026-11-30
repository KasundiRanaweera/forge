"""Shared fixtures. Everything runs offline: the model is a ScriptedProvider."""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from forge.core.types import Limits, PermissionMode
from forge.orchestrator.app import build_agent
from forge.orchestrator.session import Session
from forge.policy.rules import Settings
from forge.sandbox.shell import LocalShell
from forge.tools.interface import ToolContext


class RecordingFrontend:
    """Frontend double: records events, answers questions from a script."""

    def __init__(self, permission: str = "yes", plan_reply: tuple[str, str] = ("approve", "")) -> None:
        self.events: list[dict[str, Any]] = []
        self.permission = permission
        self.plan_reply = plan_reply
        self.asked: list[tuple[str, str]] = []
        self.plans: list[str] = []

    def emit(self, e: dict[str, Any]) -> None:
        self.events.append(e)

    async def ask_permission(self, tool: str, reason: str, args: dict[str, Any]) -> str:
        self.asked.append((tool, reason))
        return self.permission

    async def review_plan(self, plan: str) -> tuple[str, str]:
        self.plans.append(plan)
        return self.plan_reply

    def of(self, kind: str) -> list[dict[str, Any]]:
        return [e for e in self.events if e["type"] == kind]


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "src").mkdir()
    (root / "src" / "app.py").write_text("def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    return a - b\n")
    (root / "README.md").write_text("# demo\nhello world\n")
    return root


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


@pytest.fixture
def git_ws(ws: Path) -> Path:
    """The same small project, as a git repo with one commit."""
    _git(ws, "init", "-q", "-b", "main")
    _git(ws, "config", "user.email", "t@t")
    _git(ws, "config", "user.name", "t")
    from forge.orchestrator.app import ensure_forge_gitignore
    ensure_forge_gitignore(ws)
    _git(ws, "add", "-A")
    _git(ws, "commit", "-q", "-m", "init")
    return ws


@pytest.fixture
def session(ws: Path) -> Session:
    return Session(root=ws)


@pytest.fixture
async def shell(ws: Path, tmp_path: Path):  # type: ignore[no-untyped-def]
    sh = LocalShell(ws, tmp_path / "shellstate")
    yield sh
    await sh.close()


@pytest.fixture
def ctx(ws: Path, session: Session) -> ToolContext:
    return ToolContext(root=ws, session=session, egress_allowlist=["example.com"])


@pytest.fixture
async def make_agent(ws: Path, tmp_path: Path):  # type: ignore[no-untyped-def]
    agents = []

    def _make(provider=None, mode=PermissionMode.ACCEPT_EDITS, frontend=None, limits=None,
              headless=False, settings=None, root=None, resume=None, provider_for=None):  # type: ignore[no-untyped-def]
        fe = frontend or RecordingFrontend()
        a = build_agent(root or ws, fe, mode, limits or Limits(), headless=headless, provider=provider,
                        model="claude-sonnet-4-5", settings=settings or Settings(),
                        home=tmp_path / "home", resume=resume, provider_for=provider_for)
        agents.append(a)
        return a, fe

    yield _make
    for a in agents:
        await a.close()
