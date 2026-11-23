# FORGE

An autonomous, multi-agent software engineering CLI. Run it inside a repo, give it a goal, and
it explores, plans, edits, runs commands, verifies its work and reports back with evidence.

```bash
uv sync
uv run forge "add input validation to the signup endpoint and keep tests green"
uv run forge -p "fix the failing test in tests/test_auth.py" --output-format stream-json
uv run forge --resume
```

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
