# FORGE: project rules for Claude Code

## What this project is
- FORGE is a Python CLI coding agent built for the Noob Dev brief
  `Project_FORGE_Assignment_Brief.pdf` (NDV-SRS-2026-007).
- **Due:** Tue 08 Dec 2026, 1:00 PM SLST. A 90-minute viva follows.
- **Owner:** Kasundi (third-year BSc CS student). Explain every change simply, so she can answer
  viva questions about it.
- **The rule that matters most:** FORGE must NOT wrap or call Claude Code, the Claude Agent SDK,
  Aider or similar agents. Its agent loop, edit engine, permission engine and compactor are its
  own. Claude Code is only the assistant used while building it.

## Where things are
- `_do_not_submit/STEPS.md`: the step-by-step study guide (what was done, how, problems fixed, viva Q&A).
  **Read it first. Update it after every step**, in simple language, in the same format.
- `docs/architecture.md`: 8 layers, FR/NFR traceability table, NFR evidence table.
- `docs/adr/`: decision records 0001–0013. Add a new ADR for any new design decision.
- `docs/threat-model.md` (STRIDE), `docs/redteam-report.md` (D3), `docs/perf-results.md`,
  `docs/quality-results.md`.
- `src/forge/`: code by layer (interface, orchestrator, tools, policy, context, memory,
  sandbox, state, llm).
- `tests/`: unit, integration (cassettes), chaos, perf, redteam.

## Status (3 Dec 2026)
- Done: Steps 1–4 and Step 5A (FR-01 to FR-17). 763 tests, coverage 94%, mutation 89.1%,
  red team 0/45, CI green on all 3 operating systems.
- Step 5B (details in _do_not_submit/STEPS.md, "Step 5B"):
  - Providers: `openai:gpt-5-mini` (main; $5 prepaid credit, so spend carefully),
    `groq:openai/gpt-oss-120b` (fast tier + failover; free tier, 8k tokens/min),
    `ollama:llama3.1:8b` (local, practice only). Keys are only in env vars, never in files.
  - Real OpenAI cassettes recorded; **FR-08 done: 84.4% cache hits** (`docs/cache-results.md`).
  - Failover OpenAI → Groq has happened for real (trace `.forge/traces/20261201-180005*`).
- **Now: D4 benchmark** with `scripts/swebench_run.py` (read its docstring):
  1. `uv run python scripts/swebench_run.py --limit 5`: trial run; check cost per task
     and that patches are produced. Fix problems in FORGE if tasks fail for FORGE reasons.
  2. Full 50-task run (resumes if stopped), then `--predictions`.
  3. Grade with `sb-cli` (`pip install sb-cli` or `uv tool install sb-cli`; free API key via
     `sb-cli gen-api-key <email>`): `sb-cli submit swe-bench_verified test ...` (command printed
     by `--predictions`), then `--report <report.json>` writes `docs/benchmark-results.md`.
  4. NDV-Bench readiness: headless runs on small Python, TypeScript and Go repos.
- Then: D5 technical report (≤ 40 pages, chapters follow the grading table in brief §11),
  D6 10-minute video script, viva preparation.
- Budget: keep the mean cost ≤ $0.60/task (target ≤ $0.10 with gpt-5-mini); stop and tell
  Kasundi before spending more than about $4 in total.

## How to work
- Python 3.12+ with `uv`. Commands: `uv run pytest -q`, `uv run ruff check .`, `uv run mypy src`.
- Before every commit: ruff is clean and the full test suite passes on this Windows laptop.
- Tests must run offline. Use the scripted/fake providers or cassettes, never a live API in
  normal tests.
- Keep the existing style: docstrings at the top of modules, comments that explain *why*, type
  hints, small functions.
- Windows matters: use Git Bash paths, keep CRLF in mind, and don't assume a real console in tests.
- Mutation testing (slow): `uv run mutmut run`, then `uv run python scripts/quality_report.py`.

## Never
- Force-push, rewrite published history, or `git reset --hard` without asking.
- Commit secrets, `.env`, API keys, `mutants/`, `.forge/traces/` or `.forge/outputs/`.
- Weaken or delete a test to make it pass. Fix the cause.
- Make the repository public. The code belongs to Noob Dev.

## Commits
- One commit per step or fix, with a clear message
  (e.g. `fix: Windows CI — ...`, `Step 5B: ...`).
- After pushing, check the GitHub Actions page: it must be green on Ubuntu, macOS and Windows.
