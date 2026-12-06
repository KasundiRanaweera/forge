# FORGE

An autonomous, multi-agent software engineering CLI. Run it inside a repo, give it a goal, and
it explores, plans, edits, runs commands, verifies its work and reports back with evidence.

**Repository:** https://github.com/KasundiRanaweera/forge (private; access on request)

```bash
git clone https://github.com/KasundiRanaweera/forge.git
cd forge
uv sync
uv run forge "add input validation to the signup endpoint and keep tests green"
uv run forge -p "fix the failing test in tests/test_auth.py" --output-format stream-json
uv run forge --resume                       # continue the last session (even after a crash)
uv run forge --workflow "rename add to plus"  # fixed multi-agent pipeline (CrewAI Flow)
uv run forge -p "fix the flaky test" --git-branch --git-commit --draft-pr   # CI: branch, commit, draft PR
uv run forge --mcp-server                     # expose FORGE tools to other apps (MCP stdio)
uv run forge --sandbox container              # run commands in a locked-down container
uv run forge --dashboard                      # live dashboard at http://127.0.0.1:8737
uv run forge --replay                         # replay the last session's transcript
uv run forge -p "/review src/app.py"          # custom slash command from .forge/commands/review.md
```

## Running FORGE on another repository (for example NDV-Bench)

Install it once as a command, then run it from inside any repository:

```bash
uv tool install /path/to/forge       # puts `forge` on your PATH
cd /path/to/some/repo
export OPENAI_API_KEY=...            # or ANTHROPIC_API_KEY / GROQ_API_KEY
forge -p "fix the failing test" --output-format json --model openai:gpt-5-mini
```

The model can also be set with the `FORGE_MODEL` environment variable. Without either, FORGE uses
`anthropic:claude-sonnet-4-5`.

Headless runs can't ask for approval, so a command that would normally ask is refused. For the
same reason a headless run in `--permission-mode plan` stays read-only and gives its answer
instead of a plan; add `--approve-plan` to let it plan and then make changes. To let
FORGE run the tests in every repository, put allow rules in your user settings,
`~/.forge/settings.json`:

```json
{
  "models": {"orchestrator": "openai:gpt-5-mini", "strong": "openai:gpt-5-mini"},
  "permissions": {"allow": ["Bash(python -m pytest:*)", "Bash(pytest:*)", "Bash(npm test:*)",
                            "Bash(node --test:*)", "Bash(go test:*)", "Bash(go build:*)", "Bash(go vet:*)"]}
}
```

These rules let test code run on the host. On a machine with Docker, add `--sandbox container` to
run every command in a container that can only reach allowlisted hosts.

Extending FORGE: custom slash commands go in `.forge/commands/<name>.md` (`$ARGUMENTS`, `$1`...),
skills in `.forge/skills/<name>/SKILL.md` (only the name and description are in the prompt; the
body loads when the model calls the `Skill` tool). Traces are written to `.forge/traces/`.

Red team: `uv run python scripts/redteam_report.py` → `docs/redteam-report.md` (45 attacks, 0 breaches).

## Docs

- [docs/technical-report.pdf](docs/technical-report.pdf): the technical report (D5), also as [Markdown](docs/technical-report.md)
- [docs/architecture.md](docs/architecture.md): 8-layer architecture and FR traceability (D2, with the ADRs and threat model)
- [docs/adr/](docs/adr/): architecture decision records
- [docs/threat-model.md](docs/threat-model.md): STRIDE threat model
- [docs/redteam-report.md](docs/redteam-report.md): red-team results (deliverable D3)
- [docs/perf-results.md](docs/perf-results.md) and [docs/quality-results.md](docs/quality-results.md): performance, coverage and mutation score
- [docs/benchmark-results.md](docs/benchmark-results.md): SWE-bench Verified, 50-task sample (D4)
- [docs/ndv-readiness.md](docs/ndv-readiness.md): NDV-Bench readiness on unseen Python, TypeScript and Go repos (D4)
- [docs/cache-results.md](docs/cache-results.md): prompt-cache hit rate (FR-08)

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
uv run pytest tests/chaos tests/perf    # the 5 chaos scenarios and the performance NFRs
uv run mutmut run                       # mutation testing (Linux or WSL; slow); then scripts/quality_report.py
FORGE_CASSETTE=tests/cassettes/x.jsonl FORGE_CASSETTE_MODE=record uv run forge -p "..."  # record a cassette
```
