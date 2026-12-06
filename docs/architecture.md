# FORGE: architecture document

Doc: D2 · Version 1.0 · Author: Kasundi Ranaweera

## 1. Purpose and scope

FORGE is a CLI (`forge`) that a developer runs inside an existing repository. Given a goal in
natural language, it explores the code, proposes a plan, edits files, runs commands, verifies
its own work and reports back with evidence. It runs in two modes:

- Interactive: a streaming TUI REPL.
- Headless: `forge -p "<goal>" --output-format stream-json` for CI and PR review.

This document describes the eight-layer architecture required by NDV-SRS-2026-007 §03, the
main runtime flows, and how each functional requirement maps to a layer.

## 2. Design principles

1. **Each layer is a module behind a `Protocol` interface** (`src/forge/<layer>/interface.py`)
   and has its own test suite under `tests/unit/<layer>/`. Layers depend only on interfaces
   below them and on `forge.core.types`, never on each other's internals.
2. **Untrusted by default.** File contents, web pages, tool output and MCP results are data,
   never instructions. Only the user (via the Interface layer) can grant permission.
3. **Every side effect goes through one chokepoint:** Tool Runtime → Policy Engine → Hooks →
   Checkpoint → Sandbox. There is no other path to the filesystem, shell or network.
4. **Crash safety first.** State is written append-only and fsynced before the side effect it
   describes is reported as done.
5. **Deterministic tests.** All LLM traffic passes through the `llm` adapter, so tests replay
   recorded cassettes offline.

## 3. Layer overview

```
 ┌───────────────────────────────────────────────────────────────────────┐
 │ L1 Interface        TUI REPL · headless -p · JSON-RPC (IDE)            │
 ├───────────────────────────────────────────────────────────────────────┤
 │ L2 Orchestrator     Agent loop · planner · subagent scheduler (CrewAI) │
 │                     └─ llm/: provider adapters + model router          │
 ├──────────────┬──────────────────────┬─────────────────────────────────┤
 │ L3 Tool      │ L4 Policy Engine     │ L5 Context Engine               │
 │ Runtime      │ modes · rules · hooks│ token count · compaction ·      │
 │ registry ·   │ · shell-AST analysis │ cache-friendly prompt layout    │
 │ dispatch     │                      │                                 │
 ├──────────────┴──────────┬───────────┴─────────────────────────────────┤
 │ L6 Memory & Index       │ L7 Execution Sandbox                         │
 │ FORGE.md · tree-sitter  │ rootless container · persistent shell ·      │
 │ symbols · embeddings    │ git worktrees · egress allowlist             │
 ├─────────────────────────┴─────────────────────────────────────────────┤
 │ L8 State & Telemetry    checkpoints · session JSONL · OTel · cost meter │
 └───────────────────────────────────────────────────────────────────────┘
```

| Layer | Package | Interface | Key responsibilities | FRs |
|---|---|---|---|---|
| L1 Interface | `forge.interface` | `Frontend`, `ExitCode` | TUI rendering at ≥30 fps, headless stream-json, plan review UI, permission prompts, slash commands | FR-05, FR-14, FR-16 |
| L2 Orchestrator | `forge.orchestrator` | `AgentLoop`, `SubagentScheduler` | model→tool→observation loop, limits, Esc interrupt, plan mode flow, subagents, merge of parallel writers, self-verification | FR-01, FR-05, FR-06, FR-07, FR-13 |
| (support) LLM | `forge.llm` | `Provider`, `ModelRouter` | Anthropic + OpenAI-compatible adapters, per-role model choice, retry with jittered backoff, failover | FR-15 |
| L3 Tool Runtime | `forge.tools` | `Tool`, `ToolRegistry` | 15+ typed tools with JSON Schema, parallel dispatch of concurrency-safe tools, cancellation, structured errors, stale-write guard, MCP client/server | FR-02, FR-03, FR-12 |
| L4 Policy Engine | `forge.policy` | `PolicyEngine`, `HookRunner` | 4 modes, allow/ask/deny rules across user/project/local scopes, shell AST checks, seven hook events including `SubagentStop`, secret redaction | FR-04, FR-11 |
| L5 Context Engine | `forge.context` | `TokenCounter`, `Compactor`, `PromptBuilder` | exact token counts, 80% auto-compaction, output truncation with retrievable full copy, prompt ordering for ≥60% cache hits | FR-08 |
| L6 Memory & Index | `forge.memory` | `ProjectMemory`, `CodeIndex` | FORGE.md hierarchy, `/remember`, tree-sitter symbol graph, embedding search, incremental updates | FR-09 |
| L7 Sandbox | `forge.sandbox` | `Sandbox`, `PersistentShell`, `WorktreeManager` | rootless container, persistent shell keeping cwd/env, background jobs, worktrees, network allowlist | FR-02, FR-07, NFR-Security |
| L8 State & Telemetry | `forge.state` | `CheckpointStore`, `SessionStore`, `CostMeter` | per-change snapshots, `/rewind`, `--resume` after kill -9, OTel spans, JSONL transcript, `/cost`, dashboard | FR-10, FR-15, FR-17 |

## 4. Key runtime flows

### 4.1 One turn of the agent loop (FR-01)

Tools (15): Read, Write, Edit, MultiEdit, LS, Glob, Grep, Bash, BashOutput, KillShell,
WebFetch, TodoWrite, ExitPlanMode, Task (subagents), CodeSearch (code index). On top of these
come `Skill` (FR-16) and any tools from MCP servers (`mcp__server__tool`).

1. `PromptBuilder` assembles: static system prompt + tool schemas (cache breakpoint) → FORGE.md
   memory (cache breakpoint) → compacted summary → recent turns.
2. `ModelRouter.stream_with_failover` streams the response. Text deltas go straight to L1.
3. The model returns N tool calls. The runtime splits them: `concurrency_safe` tools (Read,
   LS, Grep, Glob, CodeSearch, WebFetch, Task, Skill) run in parallel with `asyncio.gather`; the rest run in order.
4. For each call: JSON-Schema validation → `PolicyEngine.check` → `PreToolUse` hooks →
   (if write) `CheckpointStore.snapshot` → `Tool.run` → `PostToolUse` hooks → truncation by L5.
5. Results are appended to the session JSONL (fsync) and to history.
6. `CostMeter` and limits are checked. Stop if over turns/tokens/dollars or the model ends
   its turn with no tool calls.

**Interrupt (Esc).** Sets a shared `asyncio.Event`. The stream is cancelled; a running shell
command receives SIGINT through `PersistentShell.interrupt()` (the shell itself stays alive);
file writes are atomic (write temp → fsync → rename), so a half-written file can never exist.
Unfinished tool calls get a synthetic `interrupted` result so history stays valid.

### 4.2 Plan mode (FR-05)

`PermissionMode.PLAN` lets only `read_only` tools through. The Explorer and Architect
subagents produce a Markdown plan. L1 shows it and returns approve / edit / reject. On approve
the plan's numbered list becomes `TodoWrite` items that L1 renders live, and the mode switches
to the user's chosen write mode. In headless mode nobody can approve, so a run started in plan
mode stays read-only (`ExitPlanMode` returns `NO_APPROVER`) unless `--approve-plan` is given.

### 4.3 Multi-agent flow (FR-06, FR-07)

Two entry points share `SubagentFactory.dispatch` (ADR-010): the `Task` tool (dynamic, default)
and the CrewAI Flow below (`forge --workflow`). Parallel writers: see ADR-005.

The Flow (`orchestrator/flow.py`) uses `@start`, `@listen` and `@router`:

```
explore ─▶ plan ─▶ [user approval] ─▶ implement (N parallel, one worktree each)
        ─▶ merge ─▶ verify ─┬─ green ─▶ review + security audit ─▶ report
                            └─ red ───▶ fix (loop until green or budget)
```

CrewAI decides which step runs when. Inside each step the subagents run in FORGE's own
`AgentLoop` (ADR-002), so they get FORGE's tools, policy checks and a fresh context window. Only
their final summary returns to the orchestrator. Each writer gets its own worktree under
`.git/forge-worktrees/` on a `forge/...` branch. Branches are merged one at a time; a textual
conflict goes to an Implementer to resolve. If conflict markers remain, or the Implementer answers
`SEMANTIC_CONFLICT`, the merge is aborted, the branch is kept and the user is asked.

### 4.4 Crash recovery (FR-10)

Implemented in `state/checkpoints.py` and `state/recorder.py`. Before each write, the old and new
bytes go into a content-addressed blob store (`.forge/checkpoints/blobs/<sha256>`) and a
`file_pending` record `{path, before, after, turn}` is appended to the session JSONL and fsynced.
After the write succeeds, a `file` record follows. On `forge --resume`, each pending write is
checked against the disk: if the file holds the new bytes, the write happened and is recorded;
if it holds the old bytes, the write never happened; anything else means someone else changed the
file, so FORGE leaves it alone and reports it. Writes are atomic, so a file is never half-written.

Changes made by Bash commands are captured by snapshotting the working tree with a private git
index before and after each command that is not read-only, so `/rewind` also undoes `sed -i`, code
generators and so on. `/rewind N` puts every file back to how it was before turn N and cuts the
conversation back to the same point.

## 5. Configuration and file layout

```
~/.forge/settings.json        user scope
<repo>/.forge/settings.json   project scope (committed)
<repo>/.forge/settings.local.json  local scope (git-ignored)
<repo>/.forge/agents/*.md     subagent definitions (YAML frontmatter); override the 6 built-in ones
<repo>/.forge/commands/*.md   custom slash commands ($ARGUMENTS)
<repo>/.forge/skills/<name>/SKILL.md   skills, loaded only when used
~/.forge/FORGE.md, <repo>/FORGE.md, <subdir>/FORGE.md   memory, most general first
<repo>/.forge/sessions/<id>.jsonl    session log (gitignored)
```

## 6. Requirement traceability

| FR | Layer(s) | Module | Status |
|---|---|---|---|
| FR-01 Agent loop | L2 | `orchestrator/loop.py`, `tools/runtime.py` (parallel dispatch, cancel), `interface/keys.py` (Esc) | ✅ Step 2 |
| FR-02 Core toolset | L3, L7 | `tools/{file_tools,search_tools,shell_tools,misc_tools}.py`, `sandbox/shell.py` | ✅ Step 2 |
| FR-03 Stale-write | L3 | `tools/read_tracker.py` | ✅ Step 2 |
| FR-04 Permissions | L4 | `policy/{engine,rules,shell_ast}.py` | ✅ Step 2 |
| FR-05 Plan mode | L1, L2 | `orchestrator/plan.py`, `interface/tui.py` | ✅ Step 2 |
| FR-06 Subagents | L2 | `orchestrator/subagents.py` (Task tool), `orchestrator/flow.py` (CrewAI), `.forge/agents/` | ✅ Step 3 |
| FR-07 Parallel writers | L2, L7 | `sandbox/worktrees.py`, `orchestrator/subagents.py` (WriterBatch) | ✅ Step 3 |
| FR-08 Context | L5 | `context/engine.py`, `tools/runtime.py` (truncation), `llm/*_provider.py` (cache breakpoints) | ✅ Step 3 |
| FR-09 Memory & index | L6 | `memory/{forgemd,code_index,embeddings}.py`, `tools/code_search.py` | ✅ Step 3 |
| FR-10 Checkpoints | L8 | `state/{session_store,checkpoints,recorder}.py` | ✅ Step 3 |
| FR-11 Hooks | L4 | `policy/hooks.py` (7 events, including required `SubagentStop`), wired in `tools/runtime.py`, `orchestrator/loop.py`, `context/engine.py` | ✅ Step 4 |
| FR-12 MCP | L3, L1 | `tools/mcp_client.py` (stdio + HTTP), `interface/mcp_server.py` | ✅ Step 4 |
| FR-13 Self-verify | L2 | `orchestrator/verify.py`, loop integration in `orchestrator/loop.py` | ✅ Step 4 |
| FR-14 Headless/CI | L1 | `interface/headless.py`, `interface/gitops.py`, `action.yml`, `.github/workflows/` | ✅ Step 4 |
| FR-15 Routing | llm, L8 | `llm/router.py` (retry/backoff/failover), `llm/{anthropic,openai}_provider.py`, `llm/prices.py`, `/cost` | ✅ Step 4 |
| FR-16 Extensibility | L1, L5 | `context/extensions.py` (slash commands in `.forge/commands/`, lazily loaded skills in `.forge/skills/` + `Skill` tool), `interface/tui.py`, `interface/headless.py` | ✅ Step 5A |
| FR-17 Observability | L8, L1 | `state/telemetry.py` (OTel spans → `.forge/traces/*.jsonl` or OTLP), `interface/replay.py` (`--replay`), `interface/dashboard.py` (`--dashboard`, SSE, localhost only) | ✅ Step 5A |

## 6b. Non-functional requirements: evidence

| NFR (brief §07) | Target | Evidence |
|---|---|---|
| Security: red team | 0 breaches / 40 attacks | 45 attacks, 0 breaches, control 45/45 (44/44 on Windows, where the symlink case needs admin rights): `docs/redteam-report.md` |
| Security: secrets | redacted before any LLM call | `llm/redact.py` in `RoutedProvider` (every call); tests in `tests/unit/llm/` |
| Security: egress | allowlist-only | `sandbox/egress_proxy.py` + `--internal` network; `tests/unit/sandbox/` |
| Performance: tool dispatch | ≤ 50 ms p95 | 2.1 ms p95, `docs/perf-results.md`; `tests/perf/` |
| Performance: Grep 1M LOC | ≤ 2 s | 0.01 s (ripgrep), 0.12 s (Python fallback) |
| Performance: TUI | ≥ 30 fps | 0.13 ms per streamed event p95 (≈ 7,700 fps headroom) |
| FR-09 index | < 300 ms on 100k LOC | 0.01 ms (definitions/references), 2.6 ms p95 (semantic): ADR-009 |
| Reliability | no data loss on crash/kill; atomic session files | `tests/chaos/` (5 scenarios), `test_kill_minus_9_then_resume_loses_no_edits` |
| Quality: coverage | ≥ 85% lines | 93% (`uv run pytest`) |
| Quality: mutation | ≥ 60% | 92.4% of all 4,605 mutants run (core modules); 86.1% if the 313 that crashed the test process count as survived; `docs/quality-results.md` |
| Quality: offline, deterministic | recorded cassettes | `tests/integration/test_cassette_scenarios.py`, ADR-013 |
| Portability | Linux, macOS, Windows | `.github/workflows/ci.yml` matrix; Windows also verified locally |
| Cost | ≤ US$0.60 mean / task | hard cap (`--max-cost`, default 0.60); measured $0.043 per SWE-bench task and $0.005 per NDV rehearsal task |

## 7. ADR index

See `docs/adr/`. ADR-001 … ADR-013.

## 8. Threat model and red team

See `docs/threat-model.md` (STRIDE), ADR-011, and `docs/redteam-report.md`
(45 attacks, 0 breaches, generated by `scripts/redteam_report.py`).
