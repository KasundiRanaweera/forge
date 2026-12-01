"""Wires the layers together. The CLI, the tests, the subagent factory and the CrewAI flow all
build agents through here, so the wiring lives in exactly one place.

    AgentEnv      - things shared by the main agent and all its subagents
                    (settings, frontend, model choice, code index, memory, budget, worktrees)
    build_loop()  - one AgentLoop: policy engine + tools + shell + context engine
    build_agent() - the main agent: env + loop + recorder (+ resume) + subagent factory
"""
from __future__ import annotations

import asyncio
import os
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from forge.context.engine import ContextEngine
from forge.context.extensions import SkillTool, load_commands, load_skills, skills_prompt
from forge.core.types import Limits, Message, PermissionMode, ToolError, ToolResult
from forge.llm.interface import Provider, ProviderError
from forge.llm.router import RoutedProvider
from forge.memory.code_index import CodeIndex
from forge.memory.forgemd import ProjectMemory
from forge.orchestrator.loop import AgentLoop
from forge.orchestrator.plan import PlanController
from forge.orchestrator.prompts import build_system_prompt
from forge.orchestrator.session import Session
from forge.orchestrator.subagents import SubagentFactory, TaskTool, load_specs
from forge.orchestrator.verify import Verifier, detect_commands
from forge.policy.engine import PolicyEngine
from forge.policy.hooks import HookRunner
from forge.policy.interface import Rule
from forge.policy.rules import Settings, load_settings
from forge.sandbox.detect import running_in_container
from forge.sandbox.shell import LocalShell
from forge.sandbox.worktrees import WorktreeManager, is_git_repo
from forge.state.recorder import Recorder
from forge.tools.code_search import CodeSearchTool
from forge.tools.interface import ToolContext, ToolRegistry
from forge.tools.mcp_client import MCPManager
from forge.tools.runtime import ToolRuntime, default_tools

DEFAULT_MODEL = "anthropic:claude-sonnet-4-5"
FORGE_GITIGNORE = """# FORGE runtime files. Commit agents/, commands/ and settings.json; ignore the rest.
sessions/
checkpoints/
outputs/
shell/
index/
traces/
settings.local.json
.gitignore
"""


def ensure_forge_gitignore(root: Path) -> None:
    """Keep FORGE's runtime state out of the user's git status, without them editing .gitignore."""
    p = root / ".forge" / ".gitignore"
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(FORGE_GITIGNORE, encoding="utf-8")
ProviderFor = Callable[[str, str], tuple[Provider, str]]


def find_root(start: Path) -> Path:
    try:
        out = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=start,
                             capture_output=True, text=True, timeout=5, check=False)
        if out.returncode == 0 and out.stdout.strip():
            return Path(out.stdout.strip()).resolve()
    except (OSError, subprocess.SubprocessError):
        pass
    return start.resolve()


def make_provider(spec: str, root: Path | None = None) -> tuple[Provider, str]:
    """'anthropic:claude-sonnet-4-5', 'openai:gpt-5-mini' or 'groq:openai/gpt-oss-120b',
    'ollama:qwen2.5-coder:7b' -> (provider, model id).

    With FORGE_CASSETTE set, the provider is recorded to / replayed from a cassette file."""
    cassette = os.environ.get("FORGE_CASSETTE")
    if cassette and os.environ.get("FORGE_CASSETTE_MODE", "replay") == "replay":
        from forge.llm.cassette import ReplayProvider
        return ReplayProvider(Path(cassette), str(root or "")), spec.partition(":")[2]
    provider, model = _make_real_provider(spec)
    if cassette:
        from forge.llm.cassette import RecordingProvider
        return RecordingProvider(provider, Path(cassette), str(root or "")), model
    return provider, model


def _make_real_provider(spec: str) -> tuple[Provider, str]:
    name, _, model = spec.partition(":")
    if name == "anthropic":
        from forge.llm.anthropic_provider import AnthropicProvider
        return AnthropicProvider(), model
    if name == "openai":
        from forge.llm.openai_provider import OpenAIProvider
        return OpenAIProvider(base_url=os.environ.get("OPENAI_BASE_URL")), model
    if name == "groq":  # OpenAI-compatible API; a second, independent provider for failover (FR-15)
        from forge.llm.openai_provider import GROQ_BASE_URL, OpenAIProvider
        return OpenAIProvider(key_env="GROQ_API_KEY", base_url=GROQ_BASE_URL, name="groq"), model
    if name == "ollama":  # local models: free, offline, OpenAI-compatible endpoint
        from forge.llm.openai_provider import OpenAIProvider
        from forge.llm.prices import register_local
        register_local(model)
        host = os.environ.get("OLLAMA_HOST", "http://localhost:11434").rstrip("/")
        host = host if host.startswith("http") else f"http://{host}"
        return OpenAIProvider(api_key="ollama", base_url=f"{host}/v1", name="ollama"), model
    raise ProviderError(f"unknown provider '{name}' in model spec '{spec}'")


def resolve_model_spec(wanted: str, settings: Settings, default: str) -> str:
    """'inherit' -> default; 'fast'/'strong' -> settings.models tier; 'x:y' -> as is."""
    if not wanted or wanted == "inherit":
        return default
    if ":" in wanted:
        return wanted
    tier = settings.models.get(wanted)
    return tier if isinstance(tier, str) and ":" in tier else default


@dataclass
class AgentEnv:
    root: Path
    settings: Settings
    frontend: Any
    limits: Limits
    headless: bool
    base_mode: PermissionMode
    provider_for: ProviderFor
    default_model: str
    index: CodeIndex
    memory: ProjectMemory
    session: Session                       # the MAIN agent's session
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    worktrees: WorktreeManager | None = None
    factory: SubagentFactory | None = None
    main_loop: AgentLoop | None = None
    memory_text: str = ""
    hooks: HookRunner | None = None
    mcp: MCPManager | None = None
    sandbox: Any = None                    # sandbox.container.ContainerSandbox when sandboxed
    commands: dict[str, Any] = field(default_factory=dict)   # FR-16 custom slash commands
    skills: dict[str, Any] = field(default_factory=dict)     # FR-16 lazily loaded skills

    def emit(self, e: dict[str, Any]) -> None:
        self.frontend.emit(e)

    def spent(self) -> float:
        main = self.main_loop.usage.cost_usd if self.main_loop else 0.0
        return main + (self.factory.spent_usd if self.factory else 0.0)

    def remaining_budget(self) -> float:
        return self.limits.max_cost_usd - self.spent()


def build_loop(env: AgentEnv, root: Path, mode: PermissionMode, tool_names: list[str] | None = None,
               extra_rules: list[Rule] | None = None, agent_name: str = "main", system_extra: str = "",
               model_spec: str = "inherit", limits: Limits | None = None,
               session: Session | None = None, extra_tools: list[Any] | None = None
               ) -> tuple[AgentLoop, LocalShell]:
    """One agent loop with its own policy engine, tools, shell and context engine."""
    is_main = agent_name == "main"
    emit = env.emit if is_main else _tagged_emit(env, agent_name)
    sandboxed = running_in_container() or env.sandbox is not None
    policy = PolicyEngine(mode, env.settings.rules + (extra_rules or []), root,
                          in_container=sandboxed, headless=env.headless,
                          egress_allowlist=env.settings.egress_allowlist)
    if session is None:
        session = Session(root=root, emit=emit, memory=env.memory)
    state_dir = env.root / ".forge" / "shell" / agent_name
    if env.sandbox is not None:
        from forge.sandbox.container import ContainerShell
        shell: LocalShell = ContainerShell(env.sandbox, state_dir, cwd=root)
    else:
        shell = LocalShell(root, state_dir)
    ctx = ToolContext(root=root, session=session, shell=shell, cancel_event=env.cancel_event,
                      egress_allowlist=env.settings.egress_allowlist)
    mcp_tools = list(env.mcp.tools) if env.mcp else []
    skill_tools = [SkillTool(env.skills)] if env.skills else []
    tools = default_tools() + [CodeSearchTool(env.index)] + skill_tools + mcp_tools + (extra_tools or [])
    if tool_names is not None:  # subagents: only their own tools (an `mcp__server` entry allows that server)
        tools = [t for t in tools if t.name in tool_names
                 or any(t.name.startswith(n + "__") for n in tool_names if n.startswith("mcp__"))]
    runtime = ToolRuntime(ToolRegistry(tools), policy, ctx, env.frontend.ask_permission, emit=emit,
                          hooks=env.hooks)
    spec = resolve_model_spec(model_spec, env.settings, env.default_model)
    provider, model = routed_provider(env, agent_name, spec, emit)

    has_skills = any(t.name == "Skill" for t in tools)

    def system() -> str:
        return build_system_prompt(root, plan_mode=policy.mode == PermissionMode.PLAN and is_main,
                                   project_memory=env.memory_text,
                                   skills=skills_prompt(env.skills) if has_skills else "") + system_extra

    ctx_cfg = env.settings.raw.get("context", {})
    fast = resolve_model_spec("fast", env.settings, spec)
    summariser = routed_provider(env, "summariser", fast, emit)
    context = ContextEngine(provider, model, threshold=float(ctx_cfg.get("compactThreshold", 0.8)),
                            summariser=summariser, emit=emit)
    context.hooks = env.hooks
    loop = AgentLoop(provider, model, runtime, system, limits or env.limits, emit=emit, context=context)
    loop.policy = policy
    loop.hooks = env.hooks
    if is_main:  # the orchestrator verifies the combined result; subagents don't (FR-13)
        verify_cfg = env.settings.raw.get("verify", {})
        if verify_cfg.get("enabled", True):
            loop.verifier = Verifier(detect_commands(root, env.settings.raw),
                                     max_rounds=int(verify_cfg.get("maxRounds", 3)))
    return loop, shell


def routed_provider(env: AgentEnv, agent_name: str, spec: str,
                    emit: Callable[[dict[str, Any]], None]) -> tuple[RoutedProvider, str]:
    """Wanted model + `models.fallback` chain + the main model, with retry/backoff/failover and
    secret redaction (FR-15, NFR-Security).

    A model whose provider can't be built (API key not set) is skipped, so e.g. a `fast` tier on
    Groq quietly uses the main model when only an OpenAI key (or only Ollama) is available.
    If nothing in the chain can be built, the first error is raised."""
    fallbacks = env.settings.models.get("fallback", [])
    wanted = [spec, *(fallbacks if isinstance(fallbacks, list) else [fallbacks]), env.default_model]
    chain, first_error = [], None
    for s in dict.fromkeys(wanted):  # keep order, drop duplicates
        try:
            chain.append(env.provider_for(agent_name, s))
        except ProviderError as e:
            first_error = first_error or e
    if not chain:
        raise first_error or ProviderError(f"no usable model for {agent_name}")
    return RoutedProvider(chain, emit=emit), chain[0][1]


def _tagged_emit(env: AgentEnv, agent: str) -> Callable[[dict[str, Any]], None]:
    """Subagent events are tagged with the agent name; streamed text is not shown (only the
    final report matters), tool activity is."""
    def emit(e: dict[str, Any]) -> None:
        if e["type"] in ("tool_start", "tool_end", "error", "escalation", "usage"):
            env.emit({**e, "agent": agent})
    return emit


def repair_history(history: list[Message]) -> tuple[list[Message], int]:
    """After a crash an assistant message may have tool calls with no results. Add an
    INTERRUPTED result for each, right after the results that do exist, so the conversation
    is valid for the model again."""
    out: list[Message] = []
    added, i = 0, 0
    while i < len(history):
        m = history[i]
        out.append(m)
        i += 1
        if m.role == "assistant" and m.tool_calls:
            got = set()
            while i < len(history) and history[i].role == "tool":
                out.append(history[i])
                if history[i].tool_result:
                    got.add(history[i].tool_result.call_id)
                i += 1
            for c in m.tool_calls:
                if c.id not in got:
                    out.append(Message("tool", tool_result=ToolResult(c.id, False, error=ToolError(
                        "INTERRUPTED", "FORGE stopped (crash or kill) before this call reported back.",
                        "Check the current state of the files (Read them) before continuing."))))
                    added += 1
    return out, added


@dataclass
class Agent:
    loop: AgentLoop
    policy: PolicyEngine
    session: Session
    shell: LocalShell
    settings: Settings
    env: AgentEnv
    recorder: Recorder
    resume_notes: list[str] = field(default_factory=list)

    @property
    def index(self) -> CodeIndex:
        return self.env.index

    async def start(self) -> None:
        """Async part of start-up: connect MCP servers, fire the SessionStart hook."""
        if self.env.mcp:
            for t in await self.env.mcp.start():
                self.loop.runtime.registry.register(t)
        if self.env.hooks:
            await self.env.hooks.run("SessionStart", {"resumed": bool(self.resume_notes) or
                                                      bool(self.loop.history)})

    async def close(self) -> None:
        await self.shell.close()
        if self.env.mcp:
            await self.env.mcp.close()
        if self.env.sandbox is not None:
            self.env.sandbox.stop()

    def remember(self, note: str, scope: str = "project") -> Path:
        path = self.env.memory.remember(note, scope)  # type: ignore[arg-type]
        self.env.memory_text = self.env.memory.load()
        return path

    def rewind(self, to_turn: int) -> list[str]:
        self.loop.history, restored = self.recorder.rewind(to_turn, self.loop.history)
        for rel in restored:  # the model must re-read restored files before editing them
            self.session.read_tracker.forget(self.env.root / rel)
        self.env.index.update([self.env.root / r for r in restored])
        return restored


def start_sandbox(root: Path, settings: Settings) -> Any:
    from forge.sandbox.container import ContainerConfig, ContainerSandbox, container_runtime
    rt = container_runtime()
    if rt is None:
        raise ProviderError("sandbox mode 'container' needs Docker or Podman installed")
    cfg = settings.raw.get("sandbox", {})
    sb = ContainerSandbox(root, ContainerConfig(image=cfg.get("image", "forge-sandbox:latest"),
                                               allowlist=settings.egress_allowlist, runtime=rt))
    sb.start()
    return sb


def build_agent(root: Path, frontend: Any, mode: PermissionMode, limits: Limits,
                headless: bool = False, provider: Provider | None = None, model: str | None = None,
                settings: Settings | None = None, home: Path | None = None,
                after_plan_mode: PermissionMode = PermissionMode.ACCEPT_EDITS,
                provider_for: ProviderFor | None = None, resume: str | None = None,
                build_index: bool = True, sandbox_mode: str | None = None) -> Agent:
    root = root.resolve()
    ensure_forge_gitignore(root)
    settings = settings or load_settings(root, home)
    default_spec = os.environ.get("FORGE_MODEL") or settings.models.get("orchestrator", DEFAULT_MODEL)
    if provider_for is None:
        if provider is not None:
            provider_for = lambda name, spec: (provider, model or "")  # noqa: E731 - tests
        else:
            cache: dict[str, tuple[Provider, str]] = {}

            def provider_for(name: str, spec: str) -> tuple[Provider, str]:
                if spec not in cache:
                    cache[spec] = make_provider(spec, root)
                return cache[spec]
    memory = ProjectMemory(root, home)
    session = Session(root=root, emit=frontend.emit, memory=memory)
    index = CodeIndex(root)
    env = AgentEnv(root, settings, frontend, limits, headless, mode, provider_for, default_spec,
                   index, memory, session, memory_text=memory.load(Path.cwd()))
    mode_wanted = sandbox_mode or settings.raw.get("sandbox", {}).get("mode", "host")
    if mode_wanted == "container":
        env.sandbox = start_sandbox(root, settings)
    env.commands = load_commands(root, home)
    env.skills = load_skills(root, home)
    if build_index:
        index.build_in_background()
    session.change_listeners.append(index.update)
    if is_git_repo(root):
        try:
            env.worktrees = WorktreeManager(root, "s")
        except Exception:  # noqa: BLE001 - parallel writers just run without worktrees
            env.worktrees = None

    recorder = Recorder(root, None if not resume else (None if resume == "latest" else resume))
    if resume == "latest":
        from forge.state.session_store import SessionStore
        latest = SessionStore.latest(root)
        if latest:
            recorder = Recorder(root, latest)
    session.recorder = recorder
    from forge.state import telemetry
    telemetry.setup(root, recorder.session_id)  # FR-17: spans -> .forge/traces/<session>.jsonl
    env.hooks = HookRunner(settings.hooks, root, recorder.session_id, frontend.emit) if settings.hooks else None
    mcp_cfg = settings.raw.get("mcpServers", {})
    env.mcp = MCPManager(mcp_cfg, frontend.emit) if mcp_cfg else None
    if env.worktrees:
        env.worktrees.session_id = recorder.session_id
        env.worktrees.prefix = f"forge/{recorder.session_id}"

    specs = load_specs(root, home)
    max_parallel = int(settings.raw.get("subagents", {}).get("maxParallel", 3))
    factory = SubagentFactory(env, specs, max_parallel)
    env.factory = factory
    policy_holder: list[Any] = []
    extra = []
    if specs:
        task_tool = TaskTool(factory, None)
        extra.append(task_tool)
        policy_holder.append(task_tool)
    loop, shell = build_loop(env, root, mode, session=session, extra_tools=extra)
    for t in policy_holder:
        t.policy = loop.policy
    loop.extra_cost = lambda: factory.spent_usd
    env.main_loop = loop
    session.plan = PlanController(session, loop.policy, frontend.review_plan, after_plan_mode)

    notes: list[str] = []
    if resume and recorder.store.path.exists():
        loaded, notes = recorder.load()
        loop.history, added = repair_history(loaded.history)
        if added:
            notes.append(f"{added} tool call(s) had no result after the crash; marked INTERRUPTED")
            recorder.log_replace(loop.history, "resume-repair")
        session.todos = loaded.todos
        if loaded.mode and loaded.mode != PermissionMode.BYPASS.value:
            loop.policy.set_mode(PermissionMode(loaded.mode))
        if loaded.torn_lines:
            notes.append(f"ignored {loaded.torn_lines} half-written log line(s)")
    else:
        recorder.start({"root": str(root), "model": default_spec, "mode": mode.value})
    return Agent(loop, loop.policy, session, shell, settings, env, recorder, notes)
