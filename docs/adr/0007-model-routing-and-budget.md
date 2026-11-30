# ADR-007: Two providers, per-role routing, failover and hard budget cap

- Status: Accepted
- Date: 2026-11-23

## Context
FR-15 requires ≥2 providers with per-role models, retry with jittered backoff on 429/5xx,
failover, live `/cost`, and a hard budget cap. NFR-Cost requires ≤ US$0.60 mean per task.

## Decision
- Providers: **Anthropic** and **OpenAI** (the OpenAI adapter also covers any
  OpenAI-compatible endpoint). Both implement `forge.llm.interface.Provider`.
- Roles map to tiers in settings: `strong` (orchestrator, architect, implementer),
  `fast` (explorer, compaction summaries, commit messages). Cheap model for cheap work is the
  main cost lever.
- Retry: up to 4 attempts, delay `min(30, 2**n * uniform(0.5, 1.5))` seconds (cap applied
  after jitter), honouring `retry-after`. Only if nothing was streamed yet. After that, fail over to the next entry in `models.fallback`.
- Cost: a price table per model; every response's usage is priced and added to the meter
  *before* the next call. If `total + estimated_next_call > cap`, the loop stops with
  `ExitCode.BUDGET_EXCEEDED`.

## Consequences
- Failover changes tokenizer and cache; the context engine recounts on provider switch.
- Price tables must be kept up to date (single file `llm/prices.py`).
