# ADR-006: Cache-friendly prompt layout and structured compaction

- Status: Accepted (updated 2026-12-06)
- Date: 2026-11-23

## Context
FR-08 requires exact token counts per provider, auto-compaction at 80%, truncation with a
retrievable full copy, and ≥60% prompt-cache hit rate.

## Decision
- **Token counting:** Anthropic via the `messages.count_tokens` endpoint (cached per message
  hash, so each message is counted once); OpenAI via `tiktoken` with the model's encoding plus
  the documented per-message overhead.
- **Prompt order** (most stable first):
  1. tool schemas sorted by name, and the system prompt: instructions, environment, skills list,
     FORGE.md memory (cache breakpoint)
  2. compacted summary of older turns
  3. recent turns, append-only (cache breakpoint on the latest message)
  Nothing early in the prompt changes mid-session except at compaction (and once, when plan mode
  ends), so every turn re-reads the prefix from cache. Anthropic uses explicit `cache_control`;
  OpenAI caches matching prefixes automatically, and FORGE sends a `prompt_cache_key` so a
  session's calls reach the same cache.
- **Compaction** at `0.8 × window` (configurable). A summariser call produces a fixed-schema
  summary: `goal`, `plan + todo status`, `decisions`, `files touched`, `unresolved errors`,
  `next step`. The last 4 turns are kept verbatim.
- **Truncation:** tool output over 30,000 characters keeps head + tail, writes the full copy to
  `.forge/outputs/<call-id>.txt`, and tells the model it can `Read` that path.

## Consequences
- Cache hit rate is measured per run by the cost meter and reported in benchmarks.
- One extra LLM call per compaction (routed to the cheap model).
