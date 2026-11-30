"""Benchmark the code index (FR-09 target: 'where is X defined/used' < 300 ms on 100k LOC).

    uv run python scripts/bench_index.py            # generates a 100k-line repo in a temp dir
    uv run python scripts/bench_index.py PATH       # benchmark a real repository
"""
from __future__ import annotations

import random
import statistics
import sys
import tempfile
import time
from pathlib import Path

from forge.memory.code_index import CodeIndex


def make_repo(root: Path, lines_target: int = 100_000) -> int:
    rnd = random.Random(7)
    total, n = 0, 0
    while total < lines_target:
        pkg = root / f"pkg{n // 20}"
        pkg.mkdir(parents=True, exist_ok=True)
        body = [f"from pkg{max(0, n // 20 - 1)}.mod{n % 20} import helper_{rnd.randint(0, 999)}", ""]
        for c in range(5):
            body += [f"class Service{n}_{c}:", f'    """Handles order {c} for module {n}."""', ""]
            for m in range(6):
                body += [f"    def process_{m}_{c}(self, order, user):",
                         f"        total = helper_{rnd.randint(0, 999)}(order) + {m}",
                         "        if total > 10:",
                         f"            return self.process_{(m + 1) % 6}_{c}(order, user)",
                         "        return total", ""]
        body += [f"def helper_{n}(x):", "    return x * 2", ""]
        (pkg / f"mod{n % 20}.py").write_text("\n".join(body))
        total += len(body)
        n += 1
    return total


def main() -> None:
    if len(sys.argv) > 1:
        root, lines = Path(sys.argv[1]), None
    else:
        root = Path(tempfile.mkdtemp(prefix="forge-bench-"))
        lines = make_repo(root)
    idx = CodeIndex(root)
    t = time.perf_counter()
    idx.build(use_cache=False)
    cold = time.perf_counter() - t
    t = time.perf_counter()
    CodeIndex(root).build(use_cache=True)
    warm = time.perf_counter() - t
    times = {"defined": [], "used": [], "semantic": []}
    for i in range(50):
        for kind, fn in (("defined", lambda i=i: idx.where_defined(f"helper_{i}")),
                         ("used", lambda i=i: idx.where_used(f"helper_{i}")),
                         ("semantic", lambda: idx.semantic_search("process order for user", 10))):
            t = time.perf_counter()
            fn()
            times[kind].append((time.perf_counter() - t) * 1000)
    print(f"repo: {root}  lines: {lines or '?'}  {idx.stats()}")
    print(f"build: cold {cold:.1f}s, from cache {warm:.1f}s")
    for kind, ts in times.items():
        p95 = sorted(ts)[int(len(ts) * 0.95) - 1]
        print(f"{kind:9} median {statistics.median(ts):7.2f} ms   p95 {p95:7.2f} ms   max {max(ts):7.2f} ms")


if __name__ == "__main__":
    main()
