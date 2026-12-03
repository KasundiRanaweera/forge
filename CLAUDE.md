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

## Status (2 Dec 2026)
- Done: Steps 1–4 and Step 5A (FR-01 to FR-17).
  - 760 tests; coverage 94%; mutation score 89.1%; red team 0/45 breaches.
  - CI green on Ubuntu, macOS and Windows.
- Step 5B so far (details in docs/STEPS.md, section "Step 5B"):
  - Providers: `openai:gpt-5-mini` (main; account currently has NO credit),
    `groq:openai/gpt-oss-120b` (fast tier + failover; free tier, 8,000 tokens/min limit),
    `ollama:llama3.1:8b` (local; free; too weak for real tasks, so practice only).
    Keys come from env vars `OPENAI_API_KEY` / `GROQ_API_KEY`; never write them to files.
  - Failover OpenAI → Groq already worked for real (trace `.forge/traces/20261201-180005*`).
  - Real Groq cassettes recorded: feature_plan, rename (bugfix being re-recorded).
  - Cache-hit rate on Groq: 25–36% (Groq caching is best-effort). FR-08 needs ≥ 60%: expected to
    need OpenAI (FORGE sends `prompt_cache_key`). Report: `docs/cache-results.md`.
  - Bugs found by real models and fixed: missing-key crash, CodeSearch needing approval,
    invented tool names crashing on Groq, rate-limit wait not read, no-credit retries.
- Next:
  1. Finish cassettes; get FR-08 ≥ 60% evidence (likely OpenAI with ~$10 credit).
  2. D4 benchmarks: 50-task SWE-bench Verified sample (≥ 35%) + NDV-Bench readiness runs
     (Python/TypeScript/Go repos, headless), mean cost ≤ $0.60/task at list price.
  3. D5 technical report (≤ 40 pages), with chapters following the grading table (see brief §11).
  4. D6 demo video script (10 minutes).
  5. Viva preparation (Q&A in docs/STEPS.md).
- Brief: due Tue 08 Dec 2026, 1:00 PM SLST. The brief gives only "40 pages or fewer" for D5 and
  "10 minutes" for D6. There's no template.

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
