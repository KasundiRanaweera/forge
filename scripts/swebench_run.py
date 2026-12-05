"""D4: run FORGE on a fixed 50-task sample of SWE-bench Verified and collect its patches.

    uv run python scripts/swebench_run.py --limit 5 --output-dir benchmarks/swebench/trial
    uv run python scripts/swebench_run.py --max-cost 0.06 --output-dir benchmarks/swebench/final
    uv run python scripts/swebench_run.py --predictions --output-dir benchmarks/swebench/final
    uv run python scripts/swebench_run.py --report REPORT.json --output-dir benchmarks/swebench/final

How it works, per task:
  1. The task's GitHub repo is cloned once (blobless, so it's small) under ~/forge-bench/repos/,
     and checked out at the task's `base_commit` in its own folder, ~/forge-bench/work/<task id>/.
  2. FORGE runs there headless (`forge -p ... --output-format json`) with the GitHub issue as the
     goal, a hard budget cap per task (default $0.50, under the brief's $0.60 mean) and a time limit.
  3. `git diff` of what FORGE changed is the task's patch; cost, time and outcome go to the
     selected output directory's results.jsonl (one line per task: the run can stop and resume).

Grading (whether each patch really fixes the issue) is done by SWE-bench's own cloud evaluator,
`sb-cli` (pip install sb-cli), so no Docker is needed on Windows:
    sb-cli submit swe-bench_verified test --predictions_path benchmarks/swebench/predictions.json
        --run_id forge-<date> --instance_ids <the 50 ids, printed by --predictions>

The 50 tasks are drawn with a fixed seed (2026), so the sample is the same on every machine and
is written to benchmarks/swebench/sample.txt.

Safety: the repos are third-party code. FORGE may only run read-only commands, python and pytest
there (see SETTINGS below); network commands stay blocked by FORGE's policy. For full isolation
use `--sandbox container` with Docker.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "benchmarks" / "swebench"
BENCH = Path.home() / "forge-bench"
DATASET = "princeton-nlp/SWE-bench_Verified"
SEED, SAMPLE_SIZE = 2026, 50
GITHUB = "https://github.com/"

SETTINGS = {
    "models": {"orchestrator": "openai:gpt-5-mini", "strong": "openai:gpt-5-mini",
               "fast": "groq:openai/gpt-oss-120b", "fallback": ["groq:openai/gpt-oss-120b"]},
    "permissions": {"allow": ["Bash(python:*)", "Bash(python -m pytest:*)", "Bash(pytest:*)"]},
}

GOAL = """Resolve this GitHub issue in the repository in the current directory ({repo}).

<issue>
{problem}
</issue>

Inspect the relevant source and tests, then make the smallest correct change to the library source.
Do not add or modify tests, reproduction scripts, or test configuration, and do not add fake
dependency packages, shims, sitecustomize.py, or conftest.py. The project's dependencies may not
be installed: don't install or fake missing packages. If a focused test cannot run because a
dependency is missing, say so and reason from the code instead. Run the focused test when its
dependencies are available. When done, stop and summarise the change and test result in two
sentences."""


def git(*args: str, cwd: Path | None = None, check: bool = True) -> str:
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if check and r.returncode:
        raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()[:300]}")
    return r.stdout


def load_tasks() -> dict[str, dict]:
    """SWE-bench Verified (500 tasks) from Hugging Face, cached on disk after the first download."""
    cache = BENCH / "swebench_verified.json"
    if cache.exists():
        return json.loads(cache.read_text(encoding="utf-8"))
    import pyarrow.parquet as pq
    from huggingface_hub import hf_hub_download, list_repo_files
    files = [f for f in list_repo_files(DATASET, repo_type="dataset")
             if f.endswith(".parquet") and "test" in f]
    rows: list[dict] = []
    for f in files:
        rows += pq.read_table(hf_hub_download(DATASET, f, repo_type="dataset")).to_pylist()
    keep = ("instance_id", "repo", "base_commit", "problem_statement")
    tasks = {r["instance_id"]: {k: r[k] for k in keep} for r in rows}
    BENCH.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(tasks), encoding="utf-8")
    return tasks


def sample_ids(tasks: dict[str, dict]) -> list[str]:
    ids = random.Random(SEED).sample(sorted(tasks), SAMPLE_SIZE)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "sample.txt").write_text("\n".join(ids) + "\n", encoding="utf-8")
    return ids


def checkout(task: dict) -> Path:
    """A clean folder at the task's base commit (git worktree of one shared clone per repo)."""
    repo = BENCH / "repos" / task["repo"].replace("/", "__")
    if not repo.exists():
        repo.parent.mkdir(parents=True, exist_ok=True)
        print(f"  cloning {task['repo']} (first time only)...", flush=True)
        git("clone", "--filter=blob:none", "--no-checkout", "-c", "core.longpaths=true",
            f"{GITHUB}{task['repo']}.git", str(repo))
    work = BENCH / "work" / task["instance_id"]
    if work.exists():
        git("checkout", "--force", "--detach", task["base_commit"], cwd=work)
        git("clean", "-fdx", "-e", ".forge", cwd=work)
    else:
        git("worktree", "add", "--force", "--detach", str(work), task["base_commit"], cwd=repo)
    (work / ".forge").mkdir(exist_ok=True)
    (work / ".forge" / "settings.json").write_text(json.dumps(SETTINGS, indent=2), encoding="utf-8")
    exclude = Path(git("rev-parse", "--git-path", "info/exclude", cwd=work).strip())
    exclude = exclude if exclude.is_absolute() else work / exclude
    exclude.parent.mkdir(parents=True, exist_ok=True)
    if ".forge/" not in (exclude.read_text() if exclude.exists() else ""):
        with exclude.open("a") as f:
            f.write("\n.forge/\n")
    return work


def patch_of(work: Path) -> str:
    git("add", "-A", "-N", cwd=work)  # include new files in the diff (intent-to-add only)
    return git("diff", "--no-color", "--no-ext-diff", cwd=work)


def run_task(task: dict, model: str, max_cost: float, timeout_s: int) -> dict:
    work = checkout(task)
    goal = GOAL.format(repo=task["repo"], problem=task["problem_statement"].strip())
    cmd = [sys.executable, "-m", "forge.cli", "-p", goal, "--output-format", "json",
           "--model", model, "--max-cost", str(max_cost), "--max-turns", "60",
           "--permission-mode", "accept-edits"]
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    started = time.monotonic()
    try:
        r = subprocess.run(cmd, cwd=work, capture_output=True, text=True, timeout=timeout_s,
                           encoding="utf-8", errors="replace", env=env)
        out, code, err = r.stdout, r.returncode, r.stderr or ""
    except subprocess.TimeoutExpired as e:
        out, code, err = (e.stdout or "") if isinstance(e.stdout, str) else "", -1, ""
    result: dict = {}
    for line in reversed(out.strip().splitlines()):
        try:
            result = json.loads(line)
            break
        except json.JSONDecodeError:
            continue
    if not result and code != -1:
        # FORGE never started (e.g. missing API key): don't log it, or resume would skip it forever
        raise RuntimeError(f"forge exited {code}: {err.strip()[-300:]}")
    return {"instance_id": task["instance_id"], "repo": task["repo"], "model": model,
            "exit_code": code, "stop_reason": result.get("stop_reason", "timeout" if code == -1 else "?"),
            "cost_usd": result.get("cost_usd", 0.0), "max_cost_usd": max_cost,
            "seconds": round(time.monotonic() - started, 1), "patch": patch_of(work)}


def load_results() -> dict[str, dict]:
    path = OUT / "results.jsonl"
    if not path.exists():
        return {}
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return {r["instance_id"]: r for r in rows}


def write_predictions(model: str) -> None:
    res = load_results()
    preds = {i: {"model_patch": r["patch"], "model_name_or_path": f"forge-{r['model']}"}
             for i, r in res.items()}
    predictions_path = OUT / "predictions.json"
    predictions_path.write_text(json.dumps(preds, indent=1), encoding="utf-8")
    print(f"{len(preds)} predictions -> {predictions_path}")
    print("Grade them with:\n  sb-cli submit swe-bench_verified test --predictions_path "
          f"{predictions_path} --run_id forge-{time.strftime('%Y%m%d')} "
          f"--instance_ids {','.join(sorted(preds))}")


HISTORY = "## Development history"


def write_report(report_path: Path) -> None:
    """docs/benchmark-results.md from sb-cli's report JSON + our cost/time log."""
    rep = json.loads(report_path.read_text(encoding="utf-8"))
    resolved = set(rep.get("resolved_ids") or rep.get("resolved_instances") or [])
    res = load_results()
    n = len(res)
    costs = [r["cost_usd"] for r in res.values()]
    rows = [f"| `{i}` | {r['repo']} | {'✅' if i in resolved else '❌'} | ${r['cost_usd']:.3f} | "
            f"${r.get('max_cost_usd', 0.50):.3f} | {r['seconds']:.0f}s | {r['stop_reason']} | "
            f"{'yes' if r['patch'].strip() else 'no'} |"
            for i, r in sorted(res.items())]
    rate = 100 * len(resolved & set(res)) / n if n else 0
    mean = sum(costs) / n if n else 0
    text = ["# FORGE: SWE-bench Verified sample (D4)", "",
            f"- Sample: {n} tasks from SWE-bench Verified, drawn with seed {SEED} "
            f"(`{(OUT / 'sample.txt').relative_to(ROOT).as_posix()}`).",
            f"- Model: `{next(iter(res.values()))['model'] if res else '?'}`; graded by the official "
            f"SWE-bench evaluator (report `{report_path.resolve().as_posix().removeprefix(ROOT.as_posix() + '/')}`).",
            "- The task cap is checked after each model call, so one task can end slightly above it.", "",
            "| Metric | Result | Target |", "|---|---|---|",
            f"| Resolved | **{len(resolved & set(res))}/{n} = {rate:.1f}%** | ≥ 35% |",
            f"| Mean cost per task (list price) | **${mean:.3f}** | ≤ $0.60 |",
            f"| Max cost of one task | ${max(costs, default=0):.3f} | cap "
            f"${max((r.get('max_cost_usd', 0.50) for r in res.values()), default=0.50):.2f} per task |", "",
            "| Task | Repo | Resolved | Cost | Task cap | Time | Stop reason | Patch |",
            "|---|---|---|---|---|---|---|---|", *rows]
    path = ROOT / "docs" / "benchmark-results.md"
    old = path.read_text(encoding="utf-8") if path.exists() else ""
    history = old[old.index(HISTORY):] if HISTORY in old else ""  # hand-written notes survive a re-run
    path.write_text("\n".join(text) + "\n" + ("\n" + history if history else ""), encoding="utf-8")
    print(f"resolved {rate:.1f}%, mean cost ${mean:.3f} -> docs/benchmark-results.md")


def main() -> int:
    global OUT
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="openai:gpt-5-mini")
    ap.add_argument("--max-cost", type=float, default=0.50, help="hard budget cap per task (USD)")
    ap.add_argument("--timeout", type=int, default=1200, help="seconds per task")
    ap.add_argument("--limit", type=int, help="only run this many tasks of the sample (for a trial)")
    ap.add_argument("--output-dir", type=Path, default=OUT,
                    help="directory for this run's sample, results, and predictions")
    ap.add_argument("--predictions", action="store_true", help="only write predictions.json")
    ap.add_argument("--report", type=Path, help="sb-cli report JSON -> docs/benchmark-results.md")
    a = ap.parse_args()
    OUT = a.output_dir if a.output_dir.is_absolute() else ROOT / a.output_dir
    OUT.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(ROOT / "src"))
    from forge.core.dotenv import load_dotenv
    load_dotenv(ROOT / ".env")  # the FORGE subprocesses inherit these keys
    if a.report:
        write_report(a.report)
        return 0
    if a.predictions:
        write_predictions(a.model)
        return 0
    tasks = load_tasks()
    ids = sample_ids(tasks)[: a.limit or SAMPLE_SIZE]
    done = load_results()
    spent = sum(r["cost_usd"] for r in done.values())
    with (OUT / "results.jsonl").open("a", encoding="utf-8") as log:
        for n, iid in enumerate(ids, 1):
            if iid in done:
                continue
            print(f"[{n}/{len(ids)}] {iid}", flush=True)
            try:
                row = run_task(tasks[iid], a.model, a.max_cost, a.timeout)
            except Exception as e:  # noqa: BLE001 - one broken task must not stop the run
                print(f"  ✗ setup failed: {e}")
                continue
            log.write(json.dumps(row) + "\n")
            log.flush()
            spent += row["cost_usd"]
            print(f"  {row['stop_reason']}, ${row['cost_usd']:.3f}, {row['seconds']:.0f}s, "
                  f"patch {'yes' if row['patch'].strip() else 'EMPTY'}  (total ${spent:.2f})", flush=True)
    write_predictions(a.model)
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]  # Windows console is cp1252: ✓/✗ crashed
    raise SystemExit(main())
