# FORGE

An autonomous, multi-agent software engineering CLI. Run it inside a repo, give it a goal, and
it explores, plans, edits, runs commands, verifies its work and reports back with evidence.

```bash
uv sync
uv run forge "add input validation to the signup endpoint and keep tests green"
uv run forge -p "fix the failing test in tests/test_auth.py" --output-format stream-json
uv run forge --resume                       # continue the last session (even after a crash)
uv run forge --workflow "rename add to plus"  # fixed multi-agent pipeline (CrewAI Flow)
uv run forge -p "fix the flaky test" --git-branch --git-commit --draft-pr   # CI: branch, commit, draft PR
uv run forge --mcp-server                     # expose FORGE tools to other apps (MCP stdio)
uv run forge --sandbox container              # run commands in a locked-down container
```

Red team: `uv run python scripts/redteam_report.py` → `docs/redteam-report.md` (45 attacks, 0 breaches).

## Docs

- **[docs/STEPS.md](docs/STEPS.md)**: step-by-step study notes (what was built, how, how to check)
- [docs/architecture.md](docs/architecture.md): 8-layer architecture and FR traceability
- [docs/adr/](docs/adr/): architecture decision records
- [docs/threat-model.md](docs/threat-model.md): STRIDE threat model
- [docs/redteam-report.md](docs/redteam-report.md): red-team results (deliverable D3)

## Layout

| Path | Layer |
|---|---|
| `src/forge/interface/` | L1 Interface (TUI, headless, JSON-RPC) |
| `src/forge/orchestrator/` | L2 Orchestrator (agent loop, planner, subagents via CrewAI Flows) |
| `src/forge/tools/` | L3 Tool Runtime |
| `src/forge/policy/` | L4 Policy Engine |
| `src/forge/context/` | L5 Context Engine |
| `src/forge/memory/` | L6 Memory & Index |
| `src/forge/sandbox/` | L7 Execution Sandbox |
| `src/forge/state/` | L8 State & Telemetry |
| `src/forge/llm/` | Provider adapters + model router |
| `.forge/agents/` | Subagent definitions |
| `docs/` | Architecture, ADRs, threat model |

## Development

```bash
uv sync --group dev
uv run pytest           # offline, uses recorded cassettes in tests/cassettes
uv run ruff check . && uv run mypy src
```
