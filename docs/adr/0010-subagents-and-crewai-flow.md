# ADR-010: Subagents through a Task tool, plus a CrewAI Flow pipeline

- Status: Accepted
- Date: 2026-11-30

## Context
FR-06: subagents declared in `.forge/agents/*.md`, each with its own model, tools and prompt,
running in an isolated context, up to N at once. The brief makes CrewAI Flows/Crews the
orchestration backbone (ADR-001), while our own loop runs each agent (ADR-002).

## Decision
Two ways to orchestrate, sharing one implementation (`SubagentFactory.dispatch`):

1. **Dynamic (default `forge`)** - the orchestrator model calls the `Task` tool. `Task` is
   `concurrency_safe`, so several Task calls in one turn run in parallel, limited by an
   `asyncio.Semaphore(subagents.maxParallel)` (default 3).
2. **Pipeline (`forge --workflow`)** - a CrewAI `Flow` (`orchestrator/flow.py`):
   `@start explore → @listen plan → @router approve → implement → @router verify ⇄ fix →
   review`. CrewAI decides which step runs when; every step calls `dispatch`.

Each subagent gets a **fresh history**, only the tools named in its file (a pattern like
`Bash(git diff:*)` also becomes an allow rule), its own shell, read tracker and policy engine.
Read-only agents run with plan-mode policy. Writers run with accept-edits **inside their own
worktree** (ADR-005), which is safe because nothing reaches the user's folder until the merge.
Only the final message returns to the caller.

**Budget:** each subagent gets `remaining budget / maxParallel`, and subagent spend is added to
the main loop's spend before every turn, so the hard cap (FR-15) covers everything.

**CrewAI output:** FORGE owns the terminal, so CrewAI's own panels are switched off with its
`set_tui_mode(True)` switch, and telemetry/tracing/version checks are disabled by env vars.

## Consequences
- The safety rules are identical whichever way an agent is started.
- Subagents' streamed text is hidden; their tool calls are shown indented under their name.
- The pipeline is predictable for CI and the viva demo; the dynamic mode is more flexible.
