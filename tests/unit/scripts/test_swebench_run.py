"""The D4 runner's plumbing (checkout, patch, predictions, report) on a local fake repo."""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def sb(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("swebench_run", ROOT / "scripts" / "swebench_run.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "BENCH", tmp_path / "bench")
    monkeypatch.setattr(mod, "OUT", tmp_path / "out")
    monkeypatch.setattr(mod, "ROOT", tmp_path)
    (tmp_path / "docs").mkdir()
    # a "GitHub" with one repo, served from the local disk
    src = tmp_path / "gh" / "acme" / "lib.git"
    src.mkdir(parents=True)
    run = lambda *a: subprocess.run(["git", *a], cwd=src, check=True, capture_output=True)  # noqa: E731
    run("init", "-q")
    run("config", "user.email", "t@t")
    run("config", "user.name", "t")
    (src / "lib.py").write_text("def f():\n    return 1\n")
    run("add", "-A")
    run("commit", "-qm", "base")
    base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=src, capture_output=True, text=True).stdout.strip()
    monkeypatch.setattr(mod, "GITHUB", (tmp_path / "gh").as_uri() + "/")
    return mod, {"instance_id": "acme__lib-1", "repo": "acme/lib", "base_commit": base,
                 "problem_statement": "f() should return 2"}


def test_checkout_patch_and_reset(sb):
    mod, task = sb
    work = mod.checkout(task)
    assert (work / "lib.py").read_text() == "def f():\n    return 1\n"
    assert json.loads((work / ".forge" / "settings.json").read_text())["models"]["orchestrator"] == "openai:gpt-5-mini"
    (work / "lib.py").write_text("def f():\n    return 2\n")
    (work / "new.py").write_text("x = 1\n")
    patch = mod.patch_of(work)
    assert "+    return 2" in patch and "new.py" in patch and ".forge" not in patch
    work2 = mod.checkout(task)  # second run of the same task starts clean
    assert work2 == work and (work / "lib.py").read_text().endswith("return 1\n") and not (work / "new.py").exists()
    assert mod.patch_of(work) == ""


def test_run_task_with_a_fake_forge(sb, monkeypatch):
    mod, task = sb

    def fake_run(cmd, cwd, env):
        assert cmd[:3] == [sys.executable, "-m", "forge.cli"] and "--max-cost" in cmd
        assert env["PYTHONIOENCODING"] == "utf-8"
        goal = cmd[cmd.index("-p") + 1]
        assert "f() should return 2" in goal
        assert "Do not add or modify tests, reproduction scripts, or test configuration" in goal
        assert "Run the focused test" in goal
        (Path(cwd) / "lib.py").write_text("def f():\n    return 2\n")
        return subprocess.CompletedProcess(cmd, 0, "noise\n" + json.dumps(
            {"type": "result", "stop_reason": "done", "cost_usd": 0.0123}) + "\n", "")
    real = subprocess.run
    monkeypatch.setattr(mod.subprocess, "run", lambda cmd, *a, **k: fake_run(cmd, k["cwd"], k["env"])
                        if cmd[0] == sys.executable else real(cmd, *a, **k))
    row = mod.run_task(task, "openai:gpt-5-mini", 0.5, 60)
    assert (row["stop_reason"], row["cost_usd"], row["exit_code"]) == ("done", 0.0123, 0)
    assert row["max_cost_usd"] == 0.5
    assert "+    return 2" in row["patch"]

    mod.OUT.mkdir(parents=True, exist_ok=True)
    (mod.OUT / "results.jsonl").write_text(json.dumps(row) + "\n")
    mod.write_predictions("openai:gpt-5-mini")
    preds = json.loads((mod.OUT / "predictions.json").read_text())
    assert preds["acme__lib-1"]["model_name_or_path"] == "forge-openai:gpt-5-mini"

    report = mod.OUT / "report.json"
    report.write_text(json.dumps({"resolved_ids": ["acme__lib-1"]}))
    mod.write_report(report)
    md = (mod.ROOT / "docs" / "benchmark-results.md").read_text()
    assert "**1/1 = 100.0%**" in md and "$0.012" in md
    assert "| Task cap |" in md and "$0.500" in md
    (mod.ROOT / "docs" / "benchmark-results.md").write_text(md + "\n## Development history\nnotes\n")
    mod.write_report(report)  # a re-run keeps the hand-written history
    assert (mod.ROOT / "docs" / "benchmark-results.md").read_text().endswith("## Development history\nnotes\n")


def test_forge_that_never_starts_is_not_logged(sb, monkeypatch):
    """No JSON result (e.g. missing API key) must raise, so the task is retried on resume."""
    mod, task = sb
    real = subprocess.run
    monkeypatch.setattr(mod.subprocess, "run", lambda cmd, *a, **k: subprocess.CompletedProcess(
        cmd, 2, "", "forge: OPENAI_API_KEY is not set\n") if cmd[0] == sys.executable else real(cmd, *a, **k))
    with pytest.raises(RuntimeError, match="OPENAI_API_KEY is not set"):
        mod.run_task(task, "openai:gpt-5-mini", 0.5, 60)


def test_main_keeps_runs_in_the_selected_output_directory(sb, monkeypatch, tmp_path):
    mod, _ = sb
    output_dir = tmp_path / "final"
    monkeypatch.setattr(sys, "argv", ["swebench_run.py", "--limit", "1",
                                      "--output-dir", str(output_dir)])
    monkeypatch.setattr(mod, "load_tasks", lambda: {"task": {}})
    monkeypatch.setattr(mod, "sample_ids", lambda tasks: ["task"])
    monkeypatch.setattr(mod, "run_task", lambda *args: {
        "instance_id": "task", "repo": "acme/lib", "model": "openai:gpt-5-mini",
        "exit_code": 0, "stop_reason": "done", "cost_usd": 0.01, "max_cost_usd": 0.06,
        "seconds": 1.0, "patch": "diff --git a/lib.py b/lib.py\n",
    })

    assert mod.main() == 0
    assert (output_dir / "results.jsonl").exists()
    assert (output_dir / "predictions.json").exists()
    assert not (tmp_path / "out" / "predictions.json").exists()


def test_sample_is_fixed(sb):
    mod, _ = sb
    tasks = {f"t{i}": {} for i in range(500)}
    a, b = mod.sample_ids(tasks), mod.sample_ids(tasks)
    assert a == b and len(set(a)) == 50 and (mod.OUT / "sample.txt").read_text().split() == a
