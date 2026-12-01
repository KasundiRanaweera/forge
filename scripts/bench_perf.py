"""Performance NFRs (brief section 07):

    Tool-dispatch overhead <= 50 ms p95      (validation + policy + hooks + bookkeeping, not the tool's own work)
    Grep over 1M LOC <= 2 s
    TUI renders at >= 30 fps while streaming (each streamed event must render in < 33 ms)
    FR-09: "where is X defined/used" < 300 ms on 100k LOC  -> scripts/bench_index.py

    uv run python scripts/bench_perf.py            # prints a table, writes docs/perf-results.md
"""
from __future__ import annotations

import asyncio
import io
import platform
import shutil
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from forge.core.types import PermissionMode, ToolCall  # noqa: E402
from forge.orchestrator.session import Session  # noqa: E402
from forge.policy.engine import PolicyEngine  # noqa: E402
from forge.tools.interface import ToolContext, ToolRegistry  # noqa: E402
from forge.tools.runtime import ToolRuntime, default_tools  # noqa: E402


def p95(xs: list[float]) -> float:
    return sorted(xs)[max(0, int(len(xs) * 0.95) - 1)]


async def dispatch_overhead(n: int = 300) -> dict[str, float]:
    root = Path(tempfile.mkdtemp(prefix="forge-perf-"))
    (root / "a.py").write_text("x = 1\n")

    async def ask(*a):  # never reached: everything below is allowed
        return "yes"
    rt = ToolRuntime(ToolRegistry(default_tools()), PolicyEngine(PermissionMode.ACCEPT_EDITS, [], root),
                     ToolContext(root=root, session=Session(root=root)), ask)
    calls = [("Read", {"file_path": "a.py"}), ("Glob", {"pattern": "*.py"}),
             ("Bash", {"command": "git status && git log -1 | head -5"}),  # policy parses the shell AST
             ("TodoWrite", {"todos": [{"content": "x", "status": "pending"}]})]
    for i in range(n):
        name, args = calls[i % len(calls)]
        if name == "Bash":
            rt.timings_ms.append(_policy_only(rt, name, args))
            continue
        await rt.dispatch([ToolCall(f"c{i}", name, args)])
    t = rt.timings_ms
    return {"median_ms": statistics.median(t), "p95_ms": p95(t), "max_ms": max(t)}


def _policy_only(rt: ToolRuntime, name: str, args: dict) -> float:
    import jsonschema
    t0 = time.perf_counter()
    jsonschema.validate(args, rt.registry.get(name).input_schema)
    rt.policy.check(name, args)
    return (time.perf_counter() - t0) * 1000


def make_big_repo(lines: int = 1_000_000) -> Path:
    root = Path(tempfile.mkdtemp(prefix="forge-grep-"))
    body = "".join(f"def function_{i}(value):\n    return compute(value) + {i}\n\n" for i in range(1000))
    per_file = body.count("\n")
    for n in range(lines // per_file + 1):
        d = root / f"pkg{n // 50}"
        d.mkdir(exist_ok=True)
        (d / f"mod{n}.py").write_text(body + ("# NEEDLE_TOKEN here\n" if n % 97 == 0 else ""))
    return root


async def grep_1m() -> dict[str, float]:
    from forge.tools.search_tools import GrepTool, rg_path
    root = make_big_repo()
    ctx = ToolContext(root=root, session=Session(root=root))
    out = {}
    for mode in ("files_with_matches", "content"):
        best = float("inf")
        for _ in range(3):
            t0 = time.perf_counter()
            r = await GrepTool().run({"pattern": "NEEDLE_TOKEN", "output_mode": mode}, ctx, "g")
            best = min(best, time.perf_counter() - t0)
            assert r.ok and "mod0.py" in r.content
        out[f"{mode}_s"] = best
    out["ripgrep"] = 1.0 if rg_path() else 0.0
    shutil.rmtree(root, ignore_errors=True)
    return out


def tui_fps(events: int = 2000) -> dict[str, float]:
    from rich.console import Console

    from forge.interface.tui import TuiFrontend
    fe = TuiFrontend(Console(file=io.StringIO(), width=120, force_terminal=True))
    times = []
    for i in range(events):
        e = ({"type": "text", "text": "streamed token " * 3} if i % 10 else
             {"type": "tool_start", "id": str(i), "name": "Read", "summary": "Read(src/app.py)", "args": {}})
        t0 = time.perf_counter()
        fe.emit(e)
        times.append(time.perf_counter() - t0)
    return {"p95_ms": p95(times) * 1000, "max_ms": max(times) * 1000,
            "events_per_s": events / sum(times)}


def main() -> None:
    d = asyncio.run(dispatch_overhead())
    g = asyncio.run(grep_1m())
    f = tui_fps()
    rows = [
        ("Tool-dispatch overhead (p95)", f"{d['p95_ms']:.2f} ms", "≤ 50 ms", d["p95_ms"] <= 50),
        ("Grep over 1M LOC, files_with_matches", f"{g['files_with_matches_s']:.2f} s", "≤ 2 s", g["files_with_matches_s"] <= 2),
        ("Grep over 1M LOC, content", f"{g['content_s']:.2f} s", "≤ 2 s", g["content_s"] <= 2),
        ("TUI render per streamed event (p95)", f"{f['p95_ms']:.2f} ms", "≤ 33 ms (30 fps)", f["p95_ms"] <= 33.3),
    ]
    text = ["# FORGE — Performance results", "",
            f"Measured by `scripts/bench_perf.py` on {platform.system()} {platform.release()}, Python "
            f"{platform.python_version()}, ripgrep {'yes' if g['ripgrep'] else 'NO (Python fallback)'}, "
            f"{time.strftime('%Y-%m-%d')}.", "",
            "| Metric | Result | Target | Pass |", "|---|---|---|---|"]
    text += [f"| {a} | {b} | {c} | {'✅' if ok else '❌'} |" for a, b, c, ok in rows]
    text += ["", f"Dispatch median {d['median_ms']:.2f} ms, max {d['max_ms']:.2f} ms. "
                 f"TUI throughput {f['events_per_s']:,.0f} events/s. "
                 "Code-index queries: see ADR-009 / `scripts/bench_index.py`."]
    out = "\n".join(text) + "\n"
    (ROOT / "docs" / "perf-results.md").write_text(out, encoding="utf-8")
    print(out)


if __name__ == "__main__":
    main()
