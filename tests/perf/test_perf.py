"""Performance NFRs as regression tests (smaller inputs than scripts/bench_perf.py, same targets)."""
import io
import time

import pytest

from forge.core.types import PermissionMode, ToolCall
from forge.orchestrator.session import Session
from forge.policy.engine import PolicyEngine
from forge.tools import search_tools
from forge.tools.interface import ToolContext, ToolRegistry
from forge.tools.runtime import ToolRuntime, default_tools


def p95(xs):
    return sorted(xs)[int(len(xs) * 0.95) - 1]


async def test_tool_dispatch_overhead_p95_under_50ms(ws):
    async def ask(*a):
        return "yes"
    rt = ToolRuntime(ToolRegistry(default_tools()), PolicyEngine(PermissionMode.ACCEPT_EDITS, [], ws),
                     ToolContext(root=ws, session=Session(root=ws)), ask)
    for i in range(120):
        await rt.dispatch([ToolCall(f"c{i}", "Read" if i % 2 else "LS", {"file_path": "README.md"} if i % 2 else {})])
    assert p95(rt.timings_ms) < 50


def test_policy_shell_analysis_is_fast(ws):
    pe = PolicyEngine(PermissionMode.ACCEPT_EDITS, [], ws)
    cmd = "git status && git diff | head -50 && sh -c 'npm test -- --watch=false' && echo $(date)"
    t = []
    for _ in range(200):
        t0 = time.perf_counter()
        pe.check("Bash", {"command": cmd})
        t.append((time.perf_counter() - t0) * 1000)
    assert p95(t) < 50


@pytest.mark.parametrize("backend", ["rg", "python"])
async def test_grep_large_tree_under_2s(tmp_path, monkeypatch, backend):
    if backend == "python":
        monkeypatch.setattr(search_tools, "rg_path", lambda: None)
    elif not search_tools.rg_path():
        pytest.skip("ripgrep not installed")
    body = "".join(f"def f{i}(v):\n    return g(v) + {i}\n\n" for i in range(1000))
    for n in range(100):  # 300k lines; the 1M-line run is in scripts/bench_perf.py
        (tmp_path / f"m{n}.py").write_text(body + ("# NEEDLE\n" if n == 42 else ""))
    ctx = ToolContext(root=tmp_path, session=Session(root=tmp_path))
    t0 = time.perf_counter()
    r = await search_tools.GrepTool().run({"pattern": "NEEDLE", "output_mode": "content"}, ctx, "g")
    assert time.perf_counter() - t0 < 2 and "m42.py" in r.content


def test_tui_renders_streamed_events_at_30fps():
    from rich.console import Console

    from forge.interface.tui import TuiFrontend
    fe = TuiFrontend(Console(file=io.StringIO(), width=100, force_terminal=True))
    t = []
    for i in range(500):
        t0 = time.perf_counter()
        fe.emit({"type": "text", "text": "token " * 4} if i % 5 else
                {"type": "tool_start", "id": "x", "name": "Read", "summary": "Read(a.py)", "args": {}})
        t.append(time.perf_counter() - t0)
    assert p95(t) < 1 / 30
