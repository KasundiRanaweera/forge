"""Layer 2 - Subagents (FR-06) and parallel writers (FR-07).

Subagents are Markdown files with YAML frontmatter in `.forge/agents/*.md` (also
`~/.forge/agents/` for personal ones; the project wins on a name clash):

    ---
    name: reviewer
    description: Reviews a diff ...           <- shown to the orchestrator model
    model: strong                             <- tier from settings.models, a full
                                                 "provider:model" spec, or "inherit"
    tools: [Read, Glob, Grep, Bash(git diff:*)]
    writes: false                             <- false: read-only (plan-mode policy)
    ---
    The system prompt for this subagent ...

The orchestrator starts them with the `Task` tool. Each subagent gets:
  * a FRESH history (isolated context window) - only its final message goes back;
  * only the tools listed in its file (`Bash(git diff:*)` also becomes an allow rule);
  * its own shell, read tracker and policy engine;
  * a share of the remaining budget, so the hard cost cap covers subagents too.
Several Task calls in one turn run concurrently, at most `subagents.maxParallel` at a time.

Writers (writes: true) running at the same time each get their own git worktree (see
sandbox/worktrees.py). `WriterBatch` merges their branches one by one in an integration
worktree; textual conflicts go to a resolver subagent; if it can't produce a clean result the
conflict is *semantic* and is escalated (reported back so the orchestrator asks the user).
The merged result is applied to the user's folder once, through the checkpointed write path,
so /rewind can undo it.
"""
from __future__ import annotations

import asyncio
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from forge.core.types import Decision, Limits, PermissionMode, ToolResult
from forge.orchestrator.interface import SubagentSpec
from forge.policy.interface import Rule
from forge.state.telemetry import set_attrs, span
from forge.tools.interface import Tool, ToolContext

ProviderFor = Callable[[str, str], tuple[Any, str]]  # (agent name, model spec) -> (provider, model)
SUBAGENT_FOOTER = """
# You are a subagent
You were started by the FORGE orchestrator for one focused task. Nobody sees your intermediate
messages: your FINAL message is the only thing returned. Make it a complete, concise report
(at most ~300 words) with file:line references and any command output that proves your result.
"""
_TOOL_RE = re.compile(r"^(\w+)(?:\((.*)\))?$")


# ---- loading ------------------------------------------------------------------------------
def parse_agent_file(text: str, source: str = "") -> SubagentSpec:
    if not text.startswith("---"):
        raise ValueError(f"{source}: missing YAML frontmatter")
    _, front, body = text.split("---", 2)
    meta = yaml.safe_load(front) or {}
    for key in ("name", "description"):
        if not meta.get(key):
            raise ValueError(f"{source}: frontmatter needs '{key}'")
    tools = meta.get("tools", [])
    if isinstance(tools, str):
        tools = [t.strip() for t in tools.split(",") if t.strip()]
    return SubagentSpec(name=str(meta["name"]), description=str(meta["description"]).strip(),
                        model=str(meta.get("model", "inherit")), tools=[str(t) for t in tools],
                        prompt=body.strip(), writes=bool(meta.get("writes", False)))


def builtin_agents_dir() -> Path:
    """The 6 shipped agents (FR-06), so they exist in any repo: bundled in an installed wheel,
    or this source checkout's own .forge/agents (how `uv sync` installs FORGE)."""
    here = Path(__file__).resolve()
    bundled = here.parents[1] / "agents"
    return bundled if bundled.is_dir() else here.parents[3] / ".forge" / "agents"


def load_specs(root: Path, home: Path | None = None) -> dict[str, SubagentSpec]:
    specs: dict[str, SubagentSpec] = {}
    for folder in (builtin_agents_dir(), (home or Path.home()) / ".forge" / "agents", root / ".forge" / "agents"):
        for f in sorted(folder.glob("*.md")) if folder.is_dir() else []:
            spec = parse_agent_file(f.read_text(encoding="utf-8"), str(f))
            specs[spec.name] = spec  # project overrides user overrides built-in
    return specs


def split_tools(entries: list[str]) -> tuple[list[str], list[Rule]]:
    """['Read', 'Bash(git diff:*)'] -> (['Read', 'Bash'], [allow rule Bash(git diff:*)])"""
    names, rules = [], []
    for e in entries:
        m = _TOOL_RE.match(e.strip())
        if not m:
            continue
        names.append(m.group(1))
        if m.group(2):
            rules.append(Rule(Decision.ALLOW, m.group(1), m.group(2), "project"))
    return list(dict.fromkeys(names)), rules


# ---- running one subagent -----------------------------------------------------------------
@dataclass
class SubagentOutcome:
    name: str
    summary: str
    success: bool
    cost_usd: float
    stop_reason: str
    changed: list[str] = field(default_factory=list)
    merge_note: str = ""


class SubagentFactory:
    """Builds and runs isolated subagents. Shares settings, index, memory and budget with the
    main agent but nothing else."""

    def __init__(self, env: Any, specs: dict[str, SubagentSpec], max_parallel: int = 3) -> None:
        self.env = env                  # orchestrator.app.AgentEnv
        self.specs = specs
        self.max_parallel = max_parallel
        self.semaphore = asyncio.Semaphore(max_parallel)
        self.batch: WriterBatch | None = None
        self.spent_usd = 0.0            # added to the main loop's usage for the hard cap

    async def run(self, spec: SubagentSpec, task: str, root: Path | None = None,
                  extra_rules: list[Rule] | None = None, budget: float | None = None) -> SubagentOutcome:
        from forge.orchestrator.app import build_loop  # local import: app imports this module
        env = self.env
        tool_names, tool_rules = split_tools(spec.tools)
        mode = PermissionMode.ACCEPT_EDITS if spec.writes else PermissionMode.PLAN
        if spec.writes and env.base_mode == PermissionMode.BYPASS:
            mode = PermissionMode.BYPASS
        loop, shell = build_loop(
            env, root=root or env.root, mode=mode, tool_names=tool_names,
            extra_rules=tool_rules + (extra_rules or []), agent_name=spec.name,
            system_extra=f"\n# Your role: {spec.name}\n{spec.prompt}\n{SUBAGENT_FOOTER}",
            model_spec=spec.model, limits=Limits(max_turns=env.limits.max_turns,
                                                 max_cost_usd=budget if budget is not None else env.limits.max_cost_usd))
        loop.agent_name = spec.name
        try:
            result = await loop.run(task, reset_cancel=False)
        finally:
            await shell.close()
        self.spent_usd += result.usage.cost_usd
        summary = loop.history[-1].content if loop.history and loop.history[-1].role == "assistant" else result.summary
        return SubagentOutcome(spec.name, summary or "(no summary)", result.success,
                               result.usage.cost_usd, result.stop_reason)


    async def dispatch(self, spec: SubagentSpec, task: str, description: str = "",
                       call_id: str = "") -> SubagentOutcome:
        """Start one subagent the standard way: budget share, parallel slot, worktree for
        writers. Used by the Task tool and by the CrewAI flow."""
        env = self.env
        budget = max(0.0, env.remaining_budget()) / max(1, self.max_parallel)
        if budget <= 0.001:
            return SubagentOutcome(spec.name, "No budget left.", False, 0.0, "no_budget")
        env.emit({"type": "subagent_start", "id": call_id, "agent": spec.name, "description": description})
        batch: WriterBatch | None = None
        if spec.writes and env.worktrees is not None:
            if self.batch is None:
                self.batch = WriterBatch(self, env.worktrees)
            batch = self.batch
            batch.active += 1
        with span("forge.subagent", agent=spec.name, writes=spec.writes, description=description[:100]) as sp:
            try:
                async with self.semaphore:
                    if batch is not None:
                        out = await batch.run_writer(spec, task, budget)
                    else:
                        out = await self.run(spec, task, budget=budget)
            finally:
                if batch is not None:
                    await batch.finish_one()  # outside the slot: no deadlock with more writers than slots
            set_attrs(sp, success=out.success, cost_usd=round(out.cost_usd, 6), stop_reason=out.stop_reason,
                      merge=out.merge_note[:200])
        if batch is not None and batch.applied is not None and out.changed:
            out.merge_note += f"; applied to workspace ({len(batch.applied)} files total)"
        env.emit({"type": "subagent_end", "id": call_id, "agent": spec.name, "success": out.success,
                  "cost_usd": round(out.cost_usd, 5)})
        return out


# ---- parallel writers ---------------------------------------------------------------------
class WriterBatch:
    """All writer subagents started in the same orchestrator turn share one base snapshot and
    one integration worktree. The last writer to finish applies the merged result."""

    def __init__(self, factory: SubagentFactory, wt: Any) -> None:
        self.factory = factory
        self.wt = wt
        self.base = wt.snapshot_commit()
        self.integration, self.integration_branch = wt.create("integration", self.base)
        self.active = 0
        self.merge_lock = asyncio.Lock()
        self.branches: list[str] = []
        self.escalations: list[str] = []
        self.applied: list[str] | None = None
        self.done = asyncio.Event()

    async def run_writer(self, spec: SubagentSpec, task: str, budget: float) -> SubagentOutcome:
        """Run one writer in its own worktree, commit, and merge into the integration tree.
        Called while holding a parallel slot; does NOT wait for the other writers."""
        name = f"{spec.name}-{uuid.uuid4().hex[:6]}"
        path, branch = self.wt.create(name, self.base)
        self.branches.append(branch)
        try:
            out = await self.factory.run(spec, task, root=path, budget=budget)
            commit = self.wt.commit_all(path, f"forge: {spec.name}: {task[:60]}")
            out.changed = self.wt.changed_files(self.base, commit) if commit else []
            if commit:
                async with self.merge_lock:
                    out.merge_note = await self._merge(branch, spec, out)
            else:
                out.merge_note = "no file changes"
            return out
        finally:
            self.wt.remove(path)

    async def finish_one(self) -> None:
        """Called after the slot is released. The last writer applies the merged result;
        the others wait for that, so every Task result reflects the final workspace."""
        self.active -= 1
        if self.active == 0:
            await self._apply_and_close()
        else:
            await self.done.wait()

    async def _merge(self, branch: str, spec: SubagentSpec, out: SubagentOutcome) -> str:
        r = self.wt.merge(self.integration, branch)
        if r.status == "merged":
            return "merged cleanly"
        # Textual conflict: ask a resolver subagent to combine both sides in the integration tree.
        resolver = self.factory.specs.get("implementer")
        if resolver is not None:
            task = (f"A git merge in this folder has conflicts in: {', '.join(r.conflicted)}.\n"
                    "Edit each file so that BOTH sides' intended changes are kept and remove every "
                    "conflict marker (<<<<<<<, =======, >>>>>>>). Do not run git commands. If the two "
                    "changes truly contradict each other, leave the markers in place and start your "
                    "final message with SEMANTIC_CONFLICT and explain the choice the user must make.")
            res = await self.factory.run(resolver, task, root=self.integration, budget=0.10)
            left = self.wt.has_conflict_markers(self.integration, r.conflicted)
            if not left and not res.summary.startswith("SEMANTIC_CONFLICT"):
                self.wt.finish_merge(self.integration)
                return f"conflict in {', '.join(r.conflicted)} resolved automatically"
            reason = res.summary[:600]
        else:
            reason = "no resolver subagent available"
        self.wt.abort_merge(self.integration)
        msg = (f"SEMANTIC_CONFLICT with earlier writers in {', '.join(r.conflicted)}; NOT applied. "
               f"Branch {branch} kept for inspection. Ask the user how to combine them. {reason}")
        self.escalations.append(msg)
        self.factory.env.emit({"type": "escalation", "branch": branch, "files": r.conflicted,
                               "message": msg})
        return msg

    async def _apply_and_close(self) -> None:
        try:
            final = self.wt.head(self.integration)
            changed = self.wt.changed_files(self.base, final)
            session = self.factory.env.session
            # Record every file through the checkpointed path BEFORE applying, so /rewind works.
            tokens = []
            for rel in changed:
                p = self.factory.env.root / rel
                new = (self.integration / rel).read_bytes() if (self.integration / rel).exists() else b""
                tokens.append((p, session.before_write(p, new)))
            self.wt.apply_to_root(self.wt.patch(self.base, final))
            for p, token in tokens:
                session.after_write(p, token)
            self.applied = changed
        finally:
            self.wt.remove(self.integration)
            for b in self.branches:
                if not any(b in e for e in self.escalations):
                    self.wt.delete_branch(b)
            self.wt.delete_branch(self.integration_branch)
            self.factory.batch = None
            self.done.set()


# ---- the Task tool ------------------------------------------------------------------------
class TaskTool(Tool):
    name = "Task"
    read_only = True          # the subagent's own actions are checked by its own policy engine
    concurrency_safe = True   # several Task calls in one turn run in parallel
    input_schema: dict[str, Any] = {}
    description = ""

    def __init__(self, factory: SubagentFactory, policy: Any) -> None:
        self.factory = factory
        self.policy = policy
        names = sorted(factory.specs)
        self.input_schema = {
            "type": "object",
            "properties": {
                "subagent_type": {"type": "string", "enum": names},
                "description": {"type": "string", "description": "3-5 word label"},
                "prompt": {"type": "string", "minLength": 1,
                           "description": "Full, self-contained task: the subagent sees nothing else"},
            },
            "required": ["subagent_type", "prompt"],
            "additionalProperties": False,
        }
        roster = "\n".join(f"- {n}: {factory.specs[n].description}"
                           + (" (edits files; runs in its own git worktree)" if factory.specs[n].writes else "")
                           for n in names)
        self.description = (
            "Start a subagent with a fresh, isolated context to do one focused task; only its final "
            "report comes back. Call Task several times in ONE turn to run subagents in parallel "
            f"(up to {factory.max_parallel} at once). Available subagents:\n{roster}")

    async def run(self, args: dict[str, Any], ctx: ToolContext, call_id: str) -> ToolResult:
        spec = self.factory.specs.get(args["subagent_type"])
        if spec is None:
            return self.fail(call_id, "UNKNOWN_SUBAGENT", args["subagent_type"],
                             "Use one of: " + ", ".join(sorted(self.factory.specs)))
        if spec.writes and self.policy.mode == PermissionMode.PLAN:
            return self.fail(call_id, "PERMISSION_DENIED", f"{spec.name} edits files; plan mode is "
                             "read-only.", "Use read-only subagents now; submit your plan with ExitPlanMode.")
        out = await self.factory.dispatch(spec, args["prompt"], args.get("description", ""), call_id)
        if out.stop_reason == "no_budget":
            return self.fail(call_id, "BUDGET_EXCEEDED", "No budget left for a subagent.", "Finish up.")
        lines = [f"[{spec.name} finished: {out.stop_reason}, ${out.cost_usd:.4f}]", out.summary]
        if out.changed:
            lines.append("Files changed: " + ", ".join(out.changed))
        if out.merge_note:
            lines.append("Merge: " + out.merge_note)
        content = "\n".join(lines)
        if "SEMANTIC_CONFLICT" in out.merge_note:
            return self.fail(call_id, "SEMANTIC_CONFLICT", out.merge_note,
                             "Explain both versions to the user and ask which to keep.", content=content)
        return self.ok(call_id, content, changed_paths=out.changed)
