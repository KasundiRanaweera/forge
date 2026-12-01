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
- `docs/STEPS.md`: the step-by-step study guide (what was done, how, problems fixed, viva Q&A).
  **Read it first. Update it after every step**, in simple language, in the same format.
- `docs/architecture.md`: 8 layers, FR/NFR traceability table, NFR evidence table.
- `docs/adr/`: decision records 0001–0013. Add a new ADR for any new design decision.
- `docs/threat-model.md` (STRIDE), `docs/redteam-report.md` (D3), `docs/perf-results.md`,
  `docs/quality-results.md`.
- `src/forge/`: code by layer (interface, orchestrator, tools, policy, context, memory,
  sandbox, state, llm).
- `tests/`: unit, integration (cassettes), chaos, perf, redteam.

## Status (1 Dec 2026)
- Done: Steps 1–4 and Step 5A (FR-01 to FR-17).
  - 752 tests; coverage 94% on Linux, 92% on Windows.
  - Mutation score 89.1% of 2,645 checked mutants.
  - Red team: 0 breaches out of 45 attacks.
- **Open:** GitHub Actions CI fails only on Windows (run 46630965327). Ubuntu and macOS pass.
  Find out why with `gh run view 46630965327 --log-failed`.
- Next, Step 5B:
  1. Get a real API key; re-record the cassettes with `uv run python scripts/record_cassettes.py`
     (the current ones are synthetic).
  2. Measure the prompt-cache hit rate (target ≥ 60%).
  3. Benchmarks for D4: NDV-Bench readiness (≥ 65%) and a 50-task SWE-bench Verified sample
     (≥ 35%), with mean cost ≤ $0.60 per task.
  4. D5 technical report (≤ 40 pages).
  5. D6 demo video plan (10 minutes).
  6. Viva preparation.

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
