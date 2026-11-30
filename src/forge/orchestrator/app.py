"""Wires the layers together into one runnable agent. The CLI, tests and (in Step 3) the
subagent scheduler all build agents through here, so wiring lives in exactly one place."""
from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from forge.core.types import Limits, PermissionMode
from forge.llm.interface import Provider, ProviderError
from forge.orchestrator.loop import AgentLoop
from forge.orchestrator.plan import PlanController
from forge.orchestrator.prompts import build_system_prompt
from forge.orchestrator.session import Session
from forge.policy.engine import PolicyEngine
from forge.policy.rules import Settings, load_settings
from forge.sandbox.detect import running_in_container
from forge.sandbox.shell import LocalShell
from forge.tools.interface import ToolContext, ToolRegistry
from forge.tools.runtime import ToolRuntime, default_tools

DEFAULT_MODEL = "anthropic:claude-sonnet-4-5"


def find_root(start: Path) -> Path:
    try:
        out = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=start,
                             capture_output=True, text=True, timeout=5)
        if out.returncode == 0 and out.stdout.strip():
            return Path(out.stdout.strip()).resolve()
    except (OSError, subprocess.SubprocessError):
        pass
    return start.resolve()


def make_provider(spec: str) -> tuple[Provider, str]:
    """'anthropic:claude-sonnet-4-5' or 'openai:gpt-4.1' -> (provider, model id)."""
    name, _, model = spec.partition(":")
    if name == "anthropic":
        from forge.llm.anthropic_provider import AnthropicProvider
        return AnthropicProvider(), model
    if name == "openai":
        from forge.llm.openai_provider import OpenAIProvider
        return OpenAIProvider(base_url=os.environ.get("OPENAI_BASE_URL")), model
    raise ProviderError(f"unknown provider '{name}' in model spec '{spec}'")


@dataclass
class Agent:
    loop: AgentLoop
    policy: PolicyEngine
    session: Session
    shell: LocalShell
    settings: Settings

    async def close(self) -> None:
        await self.shell.close()


def build_agent(root: Path, frontend: Any, mode: PermissionMode, limits: Limits,
                headless: bool = False, provider: Provider | None = None, model: str | None = None,
                settings: Settings | None = None, home: Path | None = None,
                after_plan_mode: PermissionMode = PermissionMode.ACCEPT_EDITS) -> Agent:
    settings = settings or load_settings(root, home)
    in_container = running_in_container()
    policy = PolicyEngine(mode, settings.rules, root, in_container=in_container,
                          headless=headless, egress_allowlist=settings.egress_allowlist)
    session = Session(root=root, emit=frontend.emit)
    session.plan = PlanController(session, policy, frontend.review_plan, after_plan_mode)
    shell = LocalShell(root, root / ".forge" / "shell")
    ctx = ToolContext(root=root, session=session, shell=shell,
                      egress_allowlist=settings.egress_allowlist)
    runtime = ToolRuntime(ToolRegistry(default_tools()), policy, ctx, frontend.ask_permission,
                          emit=frontend.emit)
    if provider is None:
        spec = os.environ.get("FORGE_MODEL") or settings.models.get("orchestrator", DEFAULT_MODEL)
        provider, model = make_provider(spec)

    def system() -> str:
        return build_system_prompt(root, plan_mode=policy.mode == PermissionMode.PLAN)

    loop = AgentLoop(provider, model or "", runtime, system, limits, emit=frontend.emit)
    return Agent(loop, policy, session, shell, settings)
