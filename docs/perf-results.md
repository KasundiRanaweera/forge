# FORGE — Performance results

Measured by `scripts/bench_perf.py` on Linux 6.18.44-fc-v880, Python 3.13.18, ripgrep yes, 2026-12-01.

| Metric | Result | Target | Pass |
|---|---|---|---|
| Tool-dispatch overhead (p95) | 2.06 ms | ≤ 50 ms | ✅ |
| Grep over 1M LOC, files_with_matches | 0.01 s | ≤ 2 s | ✅ |
| Grep over 1M LOC, content | 0.01 s | ≤ 2 s | ✅ |
| TUI render per streamed event (p95) | 0.13 ms | ≤ 33 ms (30 fps) | ✅ |

Dispatch median 1.48 ms, max 3.62 ms. TUI throughput 11,526 events/s. Code-index queries: see ADR-009 / `scripts/bench_index.py`.
