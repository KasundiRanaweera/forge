# ADR-006: Cache-friendly prompt layout and structured compaction

- Status: Accepted
- Date: 2026-11-23

## Context
FR-08 requires exact token counts per provider, auto-compaction at 80%, truncation with a
retrievable full copy, and ≥60% prompt-cache hit rate.

## Decision
- **Token counting:** Anthropic via the `messages.count_tokens` endpoint (cached per message
  hash, so each message is counted once); OpenAI via `tiktoken` with the model's encoding plus
  the documented per-message overhead.
- **Prompt order** (most stable first):
  1. system prompt + tool schemas sorted by name (cache breakpoint)
  2. FORGE.md memory + subagent list (cache breakpoint)
  3. compacted summary of older turns (cache breakpoint)
  4. recent turns (append-only)
  Nothing earlier in the prompt ever changes mid-session except at compaction, so every turn
  re-reads the prefix from cache. Anthropic uses explicit `cache_control`; OpenAI caches
  matching prefixes automatically.
- **Compaction** at `0.8 × window` (configurable). A summariser call produces a fixed-schema
  summary: `goal`, `plan + todo status`, `decisions`, `files touched`, `unresolved errors`,
  `next step`. The last 4 turns are kept verbatim.
- **Truncation:** tool output over 8k tokens keeps head + tail, writes the full copy to
  `.forge/outputs/<call-id>.txt`, and tells the model it can `Read` that path.

## Consequences
- Cache hit rate is measured per run by the cost meter and reported in benchmarks.
- One extra LLM call per compaction (routed to the cheap model).
