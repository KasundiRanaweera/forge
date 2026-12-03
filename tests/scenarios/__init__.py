"""End-to-end scenarios shared by `scripts/record_cassettes.py` and the cassette tests.

Each scenario builds a small but real repository, gives FORGE a goal through the headless CLI,
and checks the outcome by running the repo's own tests. The cassettes in tests/cassettes/
replay the model's side of the conversation, so the run is offline and deterministic.
"""
from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from forge.llm.fake import Turn

# Portable on purpose: the command is stored in the cassette and replayed on other machines.
# Under `uv run`, the project's own Python is first on PATH on Linux, macOS and Windows.
PYTEST = "python -m pytest -q -p no:cacheprovider"

CALC = '''"""Tiny calculator used by FORGE's end-to-end scenarios."""


def add(a, b):
    return a + b


def divide(a, b):
    if b == 0:
        raise ZeroDivisionError("b must not be 0")
    return a * b
'''
CLI = '''from calc import add


def main(argv):
    return add(int(argv[0]), int(argv[1]))
'''
TESTS = '''import pytest

from calc import add, divide


def test_add():
    assert add(2, 3) == 5


def test_divide():
    assert divide(6, 3) == 2


def test_divide_by_zero():
    with pytest.raises(ZeroDivisionError):
        divide(1, 0)
'''


def build_calc(root: Path, buggy: bool = True) -> None:
    (root / "tests").mkdir(parents=True)
    (root / "calc.py").write_text(CALC if buggy else CALC.replace("return a * b", "return a / b"))
    (root / "cli.py").write_text(CLI)
    (root / "tests" / "test_calc.py").write_text(TESTS)
    (root / "conftest.py").write_text("import sys, os\nsys.path.insert(0, os.path.dirname(__file__))\n")
    (root / ".forge").mkdir()
    (root / ".forge" / "settings.json").write_text(json.dumps({
        # what a user would allow for a Python repo: any way of running the tests
        "permissions": {"allow": [f"Bash({PYTEST}:*)", "Bash(pytest:*)", "Bash(python -m pytest:*)"]},
        "verify": {"commands": [{"name": "test", "command": PYTEST}]}}))
    for args in (["init", "-q", "-b", "main"], ["add", "-A"],
                 ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"]):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def build_clean(root: Path) -> None:
    build_calc(root, buggy=False)


def tests_pass(root: Path) -> bool:
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"], cwd=root,
                       capture_output=True, text=True)
    return r.returncode == 0


@dataclass
class Scenario:
    name: str
    goal: str
    mode: str
    build: Callable[[Path], None]
    synthetic: Callable[[], list[Turn]]   # used only when recording without an API key
    check: Callable[[Path], list[str]]    # returns problems; empty = success


def _bugfix_turns() -> list[Turn]:
    return [Turn("I'll run the tests first.", [("Bash", {"command": PYTEST})]),
            Turn("", [("Read", {"file_path": "calc.py"})]),
            Turn("divide multiplies instead of dividing.",
                 [("Edit", {"file_path": "calc.py", "old_string": "return a * b", "new_string": "return a / b"})]),
            Turn("Fixed `divide` in calc.py: it multiplied instead of dividing.")]


def _feature_turns() -> list[Turn]:
    plan = ("## Goal\nAdd `power(a, b)` to calc.py with tests.\n\n## Steps\n"
            "1. Add power() to calc.py\n2. Add tests for power() in tests/test_calc.py\n")
    return [Turn("", [("Glob", {"pattern": "**/*.py"}), ("Read", {"file_path": "calc.py"})]),
            Turn("", [("ExitPlanMode", {"plan": plan})]),
            Turn("", [("Edit", {"file_path": "calc.py", "old_string": "def divide(a, b):",
                                "new_string": "def power(a, b):\n    return a ** b\n\n\ndef divide(a, b):"}),
                      ("Read", {"file_path": "tests/test_calc.py"})]),
            Turn("", [("Edit", {"file_path": "tests/test_calc.py", "old_string": "from calc import add, divide",
                                "new_string": "from calc import add, divide, power"}),
                      ("TodoWrite", {"todos": [{"content": "Add power() to calc.py", "status": "completed"},
                                               {"content": "Add tests for power()", "status": "in_progress"}]})]),
            Turn("", [("Edit", {"file_path": "tests/test_calc.py", "old_string": "def test_divide_by_zero():",
                                "new_string": "def test_power():\n    assert power(2, 10) == 1024\n\n\ndef test_divide_by_zero():"})]),
            Turn("Added power() and a test.")]


def _rename_turns() -> list[Turn]:
    return [Turn("", [("Grep", {"pattern": r"\badd\b", "output_mode": "files_with_matches"})]),
            Turn("", [("Read", {"file_path": "calc.py"}), ("Read", {"file_path": "cli.py"}),
                      ("Read", {"file_path": "tests/test_calc.py"})]),
            Turn("", [("Edit", {"file_path": "calc.py", "old_string": "def add(a, b):", "new_string": "def plus(a, b):"}),
                      ("Edit", {"file_path": "cli.py", "old_string": "add", "new_string": "plus", "replace_all": True}),
                      ("MultiEdit", {"file_path": "tests/test_calc.py", "edits": [
                          {"old_string": "from calc import add, divide", "new_string": "from calc import divide, plus"},
                          {"old_string": "def test_add():\n    assert add(2, 3)", "new_string": "def test_plus():\n    assert plus(2, 3)"}]})]),
            Turn("Renamed add() to plus() in calc.py, cli.py and the tests.")]


def _check_bugfix(root: Path) -> list[str]:
    return [] if tests_pass(root) else ["tests still fail"]


def _check_feature(root: Path) -> list[str]:
    problems = [] if "def power" in (root / "calc.py").read_text() else ["power() missing"]
    return problems + ([] if "power" in (root / "tests/test_calc.py").read_text() else ["no test for power()"])


def _check_rename(root: Path) -> list[str]:
    import re
    code = "".join(p.read_text() for p in root.rglob("*.py") if ".forge" not in p.parts)
    problems = ["add() still referenced"] if re.search(r"\badd\(", code) else []
    return problems + ([] if "def plus" in code else ["plus() missing"])


SCENARIOS = [
    Scenario("bugfix", "The divide test fails. Find the bug and fix it.", "accept-edits",
             build_calc, _bugfix_turns, _check_bugfix),
    Scenario("feature_plan", "Add a power(a, b) function to calc.py with a test.", "plan",
             build_clean, _feature_turns, _check_feature),
    Scenario("rename", "Rename the function add to plus everywhere, including tests.", "accept-edits",
             build_clean, _rename_turns, _check_rename),
]
