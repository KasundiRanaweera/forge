"""Record the LLM cassettes used by tests/integration/test_cassette_scenarios.py.

    uv run python scripts/record_cassettes.py                    # REAL model (needs an API key)
    uv run python scripts/record_cassettes.py --model openai:gpt-4.1
    uv run python scripts/record_cassettes.py --synthetic        # scripted model, no key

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


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("names", nargs="*", help="scenario names (default: all)")
    ap.add_argument("--model", help="model spec, e.g. anthropic:claude-sonnet-4-5")
    ap.add_argument("--synthetic", action="store_true", help="use the scripted model (no API key)")
    a = ap.parse_args()
    failed = 0
    for s in SCENARIOS:
        if a.names and s.name not in a.names:
            continue
        ok, msg = record(s, a.model, a.synthetic)
        failed += not ok
        print(f"{'✓' if ok else '✗'} {s.name}: {msg}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
