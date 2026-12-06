"""Record the LLM cassettes used by tests/integration/test_cassette_scenarios.py.

    uv run python scripts/record_cassettes.py                    # REAL model (needs an API key)
    uv run python scripts/record_cassettes.py --model openai:gpt-4.1
    uv run python scripts/record_cassettes.py --synthetic        # scripted model, no key
    uv run python scripts/record_cassettes.py --report           # cache-hit report only

After a real recording, the prompt-cache hit rate per scenario (FR-08, target >= 60%) is
written to docs/cache-results.md: cached input tokens / all input tokens, over every model call.

Each scenario runs `forge -p` headless in a fresh copy of its repo with recording switched on,
then checks the result. A cassette is only saved if the scenario succeeded.
Re-record whenever FORGE's prompts or tools change on purpose (replay will warn otherwise).
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from forge import cli  # noqa: E402
from forge.llm.fake import ScriptedProvider  # noqa: E402
from tests.scenarios import SCENARIOS  # noqa: E402

CASSETTES = ROOT / "tests" / "cassettes"


def record(scenario, model: str | None, synthetic: bool) -> tuple[bool, str]:  # type: ignore[no-untyped-def]
    work = Path(tempfile.mkdtemp(prefix=f"forge-rec-{scenario.name}-")) / "repo"
    scenario.build(work)
    tmp_cassette = work.parent / "cassette.jsonl"
    env = {"FORGE_CASSETTE": str(tmp_cassette), "FORGE_CASSETTE_MODE": "record"}
    argv = ["-p", scenario.goal, "--output-format", "json", "--permission-mode", scenario.mode,
            "--max-cost", "1.00"] + (["--model", model] if model else [])
    if scenario.mode == "plan":  # a headless plan run stays read-only unless told to approve its plan
        argv.append("--approve-plan")
    patches = [mock.patch.dict(os.environ, env)]
    if synthetic:
        scripted = ScriptedProvider(scenario.synthetic())
        patches.append(mock.patch("forge.orchestrator.app._make_real_provider",
                                  lambda spec: (scripted, spec.partition(":")[2])))
    out = io.StringIO()
    old = Path.cwd()
    try:
        os.chdir(work)
        with contextlib.ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            stack.enter_context(contextlib.redirect_stdout(out))
            code = cli.main(argv)
    finally:
        os.chdir(old)
    problems = scenario.check(work)
    if code != 0 or problems:
        return False, f"exit {code}, problems {problems}; output: {out.getvalue()[-500:]}"
    if synthetic:  # mark it, so nobody mistakes it for a real model recording
        lines = tmp_cassette.read_text(encoding="utf-8").splitlines()
        meta = json.loads(lines[0])
        meta["synthetic"] = True
        lines[0] = json.dumps(meta)
        tmp_cassette.write_text("\n".join(lines) + "\n", encoding="utf-8")
    CASSETTES.mkdir(parents=True, exist_ok=True)
    (CASSETTES / f"{scenario.name}.jsonl").write_text(tmp_cassette.read_text(encoding="utf-8"), encoding="utf-8")
    cost = json.loads(out.getvalue().splitlines()[-1]).get("cost_usd", 0)
    return True, f"ok, ${cost:.4f}"


def cache_stats(path: Path) -> tuple[int, int, int, int]:
    """(model calls, uncached input, cached input, output) summed over a cassette."""
    calls = fresh = cached = out = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        rec = json.loads(line)
        if rec.get("type") != "call":
            continue
        calls += 1
        for ev in rec["events"]:
            if ev.get("kind") == "done" and ev.get("usage"):
                i, o, r, _w = ev["usage"]
                fresh, cached, out = fresh + i, cached + r, out + o
    return calls, fresh, cached, out


def write_report() -> float:
    rows, all_fresh, all_cached = [], 0, 0
    meta = {}
    for s in SCENARIOS:
        path = CASSETTES / f"{s.name}.jsonl"
        if not path.exists():
            continue
        this = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
        if this.get("synthetic"):
            continue  # scripted, not a real model: says nothing about caching
        meta = this
        calls, fresh, cached, out = cache_stats(path)
        total = fresh + cached
        all_fresh, all_cached = all_fresh + fresh, all_cached + cached
        rows.append(f"| {s.name} | `{this.get('provider', '?')}` | {calls} | {total:,} | {cached:,} | {out:,} | "
                    f"{100 * cached / total if total else 0:.1f}% |")
    rate = 100 * all_cached / (all_fresh + all_cached) if all_fresh + all_cached else 0.0
    if meta.get("provider") == "ollama":  # Ollama reuses its cache but doesn't report cached tokens
        print("recorded with Ollama: it doesn't report cached tokens, so no cache-hit report "
              "(measure FR-08 with OpenAI or Groq)")
        return rate
    text = ["# FORGE: prompt-cache results (FR-08)", "",
            f"Last recorded {meta.get('recorded_at', '?')}. Synthetic cassettes are left out.", "",
            "Cache-hit rate = cached input tokens / all input tokens, over every model call.", "",
            "| Scenario | Provider | Model calls | Input tokens | Cached | Output tokens | Cache hits |",
            "|---|---|---|---|---|---|---|", *rows, "",
            f"**Overall cache-hit rate: {rate:.1f}%** (target >= 60%).", "",
            "The prompt prefix (system prompt, tools, environment, skills, memory) never changes "
            "within a session, so every call after the first can reuse it. Providers only cache "
            "prefixes of 1,024+ tokens, so the very first call of a session is always a miss."]
    (ROOT / "docs" / "cache-results.md").write_text("\n".join(text) + "\n", encoding="utf-8")
    print(f"cache-hit rate {rate:.1f}% -> docs/cache-results.md")
    return rate


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("names", nargs="*", help="scenario names (default: all)")
    ap.add_argument("--model", help="model spec, e.g. anthropic:claude-sonnet-4-5")
    ap.add_argument("--synthetic", action="store_true", help="use the scripted model (no API key)")
    ap.add_argument("--report", action="store_true", help="only write docs/cache-results.md")
    a = ap.parse_args()
    if a.report:
        write_report()
        return 0
    failed = 0
    for s in SCENARIOS:
        if a.names and s.name not in a.names:
            continue
        ok, msg = record(s, a.model, a.synthetic)
        failed += not ok
        print(f"{'✓' if ok else '✗'} {s.name}: {msg}")
    if not a.synthetic and failed < sum(1 for s in SCENARIOS if not a.names or s.name in a.names):
        write_report()  # only when at least one real cassette was recorded
    return 1 if failed else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]  # Windows console is cp1252: ✓/✗ crashed
    raise SystemExit(main())
