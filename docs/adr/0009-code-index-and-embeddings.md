# ADR-009: In-memory tree-sitter symbol index with hashed embeddings

- Status: Accepted
- Date: 2026-11-30

## Context
FR-09 needs "where is X defined / used" in under 300 ms on 100k LOC, a semantic (embedding)
index, and incremental updates when files change. It must also work offline, on Windows, and
give the same answers every test run.

## Options considered
| Option | Problem |
|---|---|
| grep on every query | Slow on big repos; can't tell definitions from uses |
| ctags / LSP servers | External binaries per language; hard on Windows |
| `tree-sitter-language-pack` | Downloads grammars at runtime; timed out on Windows (see ADR-003) |
| Provider embedding API | Needs network + key, costs money, makes tests non-deterministic |

## Decision
- **Parsing:** bundled grammar wheels (`tree-sitter-python`, `-javascript`, `-typescript`,
  `-go`). One iterative walk per file collects definitions (function, class, method, interface,
  type, enum) and every identifier occurrence (references).
- **Storage:** plain dictionaries `name -> [(file, line)]`, so a query is a dict lookup.
  Saved gzipped to `.forge/index/index.json.gz` and reused across sessions.
- **Incremental:** FORGE's own writes call `CodeIndex.update()` straight away (via
  `Session.change_listeners`); before a query, files whose mtime/size changed are re-parsed,
  at most every 2 s.
- **Embeddings:** feature hashing of identifier sub-words, 5-letter stems and character
  trigrams into 512-dim vectors (`HashingEmbedder`). No download, no network, deterministic.
  Vectors are cached per symbol, so an update only embeds new symbols. `Embedder` is a
  Protocol, so a provider model can replace it later.
- The index builds in a background thread at startup.

## Measured (scripts/bench_index.py, 100k generated Python LOC, 18k symbols)
| | median | p95 | max |
|---|---|---|---|
| where defined | 0.01 ms | 0.01 ms | 0.03 ms |
| where used | 0.01 ms | 0.02 ms | 0.03 ms |
| semantic | 1.9 ms | 2.6 ms | 3.9 ms |
Cold build 2.1 s; reload from cache 1.3 s.

## Consequences
- Far under the 300 ms target; easy to explain and test.
- References are name-based (no type resolution): two unrelated `save()` methods share
  references. Acceptable for navigation; the agent confirms with Read.
- Hashed embeddings understand shared words, not true synonyms ("remove" vs "delete").
