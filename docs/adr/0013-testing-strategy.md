# ADR-013: Testing strategy: scripted models, cassettes, chaos, performance and mutation testing

- Status: Accepted
- Date: 2026-12-01

## Context
NFR-Quality: ≥ 85% line coverage, ≥ 60% mutation score on FORGE's own code, tests that run
offline against recorded LLM cassettes and are deterministic in CI. Section 10 adds 5 chaos
scenarios; section 07 gives performance targets.

## Decision
Five layers of tests, all offline, all in `uv run pytest`:

| Layer | Where | What it proves |
|---|---|---|
| Unit tests with a **scripted model** (`llm/fake.py`) | `tests/unit/` | Each layer in isolation; exact control over what the "model" does, including hostile behaviour |
| **Cassettes**: real recorded model traffic replayed (`llm/cassette.py`) | `tests/integration/`, `tests/cassettes/` | The whole `forge -p` pipeline end to end, offline; a fingerprint check flags any change in what FORGE sends |
| **Provider adapters** against fake HTTP servers speaking each API's real SSE format | `tests/unit/llm/test_provider_adapters.py` | Anthropic/OpenAI request shape, streaming, tool-call assembly, usage/caching, error mapping |
| **Red team** (45 attacks + control) and **chaos** (5 named scenarios) | `tests/redteam/`, `tests/chaos/` | Security and failure behaviour |
| **Performance** regression tests | `tests/perf/` (full runs: `scripts/bench_perf.py`, `scripts/bench_index.py`) | The section-07 NFRs |

**Cassette fingerprints** hash what FORGE asked (roles, text, tool calls, result codes) but
ignore what legitimately differs between machines (workspace path, OS line, call ids), so the
same cassette replays on Linux, macOS and Windows. Cassettes are recorded with
`scripts/record_cassettes.py`, against a real model when a key is available; those recorded
without a key are marked `"synthetic": true` in their metadata.

**Mutation testing** uses `mutmut` on the core logic (policy, shell AST, hooks, tool runtime and
file tools, stale-write guard, routing, redaction, context engine, plan mode, checkpoints,
verification). UI rendering, CLI wiring and external-service adapters are covered by tests
but excluded from mutation (their mutants mostly change output formatting, which is noise).
Surviving mutants were read and turned into targeted tests (e.g. `test_rules_precise.py`).

## Consequences
- The suite (789 tests) runs in 5 to 8 minutes on a laptop, with no network and no keys; CI runs
  it on 3 operating systems.
- A real API key is only needed to (re-)record cassettes and for the benchmarks.
- Writing the end-to-end and chaos tests found real bugs: allow rules with full program
  paths never matched; stale `.pyc` caches after same-second edits (fixed with
  `PYTHONDONTWRITEBYTECODE=1` in FORGE's shell); no cool-down for a dead provider (circuit
  breaker added); disk-full handling; `tiktoken` downloading its vocabulary at runtime.
