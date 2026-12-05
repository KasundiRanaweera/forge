"""NDV readiness tasks are fair: each hidden test fails on the starting repo and passes after the
reference fix. Offline, no model. A task whose toolchain (node, go) is missing is skipped."""
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location("ndv_readiness", ROOT / "scripts" / "ndv_readiness.py")
ndv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ndv)


@pytest.mark.parametrize("task", ndv.TASKS, ids=[t["id"] for t in ndv.TASKS])
def test_hidden_tests_fail_before_and_pass_after_the_reference_fix(task, tmp_path):
    if (tool := ndv.missing_tool(task)):
        pytest.skip(f"{tool} is not installed")
    before, after = tmp_path / "before", tmp_path / "after"
    ndv.build(task, before)
    assert ndv.score(task, before)[0] is False, "the task is already solved before FORGE runs"
    ndv.build(task, after)
    ndv.apply_solution(task, after)
    ok, detail = ndv.score(task, after)
    assert ok, detail


def test_task_set_covers_the_brief():
    kinds = " ".join(t["kind"] for t in ndv.TASKS)
    langs = {t["lang"] for t in ndv.TASKS}
    for k in ("bug fix", "feature", "refactor", "test writing", "dependency migration"):
        assert k in kinds
    assert {"Python", "TypeScript", "Go", "Python + TypeScript"} <= langs
    assert len([f for f in ndv.PY_REPO if "get_qty" in f or "/reports/r" in f]) == 10


def test_run_task_scores_with_a_fake_forge(tmp_path, monkeypatch):
    task = next(t for t in ndv.TASKS if t["id"] == "py-bugfix")
    real = subprocess.run

    def fake_run(cmd, *a, **k):
        if cmd[:3] == [ndv.sys.executable, "-m", "forge.cli"]:
            ndv.apply_solution(task, Path(k["cwd"]))  # "FORGE" fixes the bug
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"stop_reason": "done", "cost_usd": 0.01}), "")
        return real(cmd, *a, **k)
    monkeypatch.setattr(ndv.subprocess, "run", fake_run)
    monkeypatch.setattr(ndv, "ROOT", tmp_path)
    (tmp_path / "docs").mkdir()
    row = ndv.run_task(task, "openai:gpt-5-mini", 0.1, 60)
    assert row["passed"] and row["stop_reason"] == "done" and row["cost_usd"] == 0.01
    ndv.write_report([row])
    assert "**1/1 = 100%**" in (tmp_path / "docs" / "ndv-readiness.md").read_text(encoding="utf-8")


def test_hidden_go_tests_cannot_clash_with_the_agents_own_tests():
    """Go rejects two functions with one name in a package. An agent that adds its own
    TestMedianEven must not fail the build of a correct fix (this happened once)."""
    import re
    for task in ndv.TASKS:
        for name, text in task["hidden"].items():
            if name.endswith("_test.go"):
                for fn in re.findall(r"^func (Test\w+)", text, re.M):
                    assert fn.startswith("TestHidden"), f"{task['id']}: {fn}"


def test_regenerating_the_report_keeps_the_no_permission_section(tmp_path, monkeypatch):
    monkeypatch.setattr(ndv, "ROOT", tmp_path)
    (tmp_path / "docs").mkdir()
    report = tmp_path / "docs" / "ndv-readiness.md"
    report.write_text("old table\n" + ndv.NO_PERMISSION + "\n\nmeasured once\n", encoding="utf-8")
    row = {"id": "py-bugfix", "lang": "Python", "kind": "bug fix", "model": "m", "passed": True,
           "cost_usd": 0.01, "seconds": 5, "stop_reason": "done"}
    ndv.write_report([row])
    text = report.read_text(encoding="utf-8")
    assert "old table" not in text and "1/1" in text and text.endswith("measured once\n")
