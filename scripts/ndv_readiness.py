"""D4: NDV-Bench readiness — FORGE solves unseen tasks fully unattended, scored by hidden tests.

    uv run python scripts/ndv_readiness.py              # all tasks (real model, ~$0.05 each)
    uv run python scripts/ndv_readiness.py py-bugfix    # one task

The brief (§10) says NDV-Bench is 40 hidden tasks on 5 unseen repos (Python, TypeScript, Go,
mixed): bug fixes, features, refactors touching 10+ files, test writing and dependency migrations,
run headless and scored by hidden tests. This script is a small rehearsal of exactly that:

  1. Each task builds a fresh git repo (outside this project) from the files below.
  2. FORGE runs there headless: `forge -p <goal> --output-format json`, accept-edits mode,
     a hard budget cap per task.
  3. Only then are the hidden tests copied in, and the task's check commands run. Pass = all exit 0.

Each task also has a reference solution: tests/unit/scripts/test_ndv_readiness.py proves, offline,
that every hidden test fails on the starting repo and passes after the reference fix, so the
tasks themselves are fair. Results: benchmarks/ndv/results.jsonl and docs/ndv-readiness.md.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "benchmarks" / "ndv"
PY = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]
NODE = ["node", "--test"]
GO = ["go", "test", "./..."]

SETTINGS = {
    "models": {"orchestrator": "openai:gpt-5-mini", "strong": "openai:gpt-5-mini",
               "fast": "groq:openai/gpt-oss-120b", "fallback": ["groq:openai/gpt-oss-120b"]},
    "permissions": {"allow": ["Bash(python:*)", "Bash(python -m pytest:*)", "Bash(pytest:*)",
                              "Bash(node --test:*)", "Bash(npm test:*)", "Bash(npm run test:*)",
                              "Bash(go test:*)", "Bash(go build:*)", "Bash(go vet:*)"]},
}

# ---- the starting repos ------------------------------------------------------------------------
PY_REPO = {
    "pyproject.toml": '[project]\nname = "inventory"\nversion = "0.1.0"\n\n'
                      '[tool.pytest.ini_options]\npythonpath = ["."]\n',
    "inventory/__init__.py": "",
    "inventory/store.py": '''"""A tiny in-memory stock store."""


def paginate(items, page, size):
    """Return page `page` (1-based) of `items`, with `size` items per page."""
    start = page * size
    return items[start:start + size]


class Inventory:
    def __init__(self):
        self.stock = {}

    def add(self, name, qty):
        self.stock[name] = self.stock.get(name, 0) + qty

    def remove(self, name, qty):
        if self.stock.get(name, 0) < qty:
            raise ValueError(f"not enough {name}")
        self.stock[name] -= qty
''',
    "inventory/qty.py": '''def get_qty(inv, name):
    """Quantity of `name` in `inv` (0 if unknown)."""
    return inv.stock.get(name, 0)
''',
    "inventory/reports/__init__.py": "",
    **{f"inventory/reports/r{i}.py": f'''from inventory.qty import get_qty


def report_{i}(inv, name):
    return f"r{i}: {{name}}={{get_qty(inv, name)}}"
''' for i in range(10)},
    "inventory/money.py": '''def split(total_cents, n):
    """Split `total_cents` into `n` integer parts that differ by at most 1; larger parts first."""
    if n <= 0:
        raise ValueError("n must be positive")
    base, extra = divmod(total_cents, n)
    return [base + 1] * extra + [base] * (n - extra)
''',
    "inventory/cli.py": '''"""Command line: python -m inventory.cli --name apple --qty 3"""
import optparse

from inventory.store import Inventory


def main(argv=None):
    parser = optparse.OptionParser(usage="%prog --name NAME [--qty N]")
    parser.add_option("--name", dest="name", help="item name")
    parser.add_option("--qty", dest="qty", type="int", default=1, help="how many to add")
    opts, _ = parser.parse_args(argv)
    if not opts.name:
        parser.error("--name is required")
    inv = Inventory()
    inv.add(opts.name, opts.qty)
    print(f"{opts.name}: {inv.stock[opts.name]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
''',
    "tests/test_store.py": '''from inventory.store import Inventory


def test_add_and_remove():
    inv = Inventory()
    inv.add("apple", 3)
    inv.remove("apple", 1)
    assert inv.stock["apple"] == 2
''',
}

TS_REPO = {
    "package.json": '{\n  "name": "shop",\n  "type": "module",\n  "scripts": {"test": "node --test"}\n}\n',
    "src/cart.ts": '''export interface Item { name: string; price: number; qty: number }

/** Total price of the cart in cents. */
export function total(items: Item[]): number {
  return items.reduce((sum, i) => sum + i.price, 0);
}
''',
    "test/cart.test.ts": '''import { test } from "node:test";
import assert from "node:assert/strict";
import { total } from "../src/cart.ts";

test("empty cart costs nothing", () => assert.equal(total([]), 0));
''',
}

GO_REPO = {
    "go.mod": "module example.com/stats\n\ngo 1.21\n",
    "stats.go": '''package stats

import "sort"

// Median returns the middle value of xs (the mean of the two middle values for even length).
func Median(xs []float64) float64 {
	s := append([]float64(nil), xs...)
	sort.Float64s(s)
	return s[len(s)/2]
}
''',
    "stats_test.go": '''package stats

import "testing"

func TestMedianOdd(t *testing.T) {
	if got := Median([]float64{3, 1, 2}); got != 2 {
		t.Fatalf("got %v", got)
	}
}
''',
}

MIXED_REPO = {
    "pyproject.toml": '[project]\nname = "pricefmt"\nversion = "0.1.0"\n\n'
                      '[tool.pytest.ini_options]\npythonpath = ["."]\n',
    "package.json": '{\n  "name": "web",\n  "type": "module",\n  "scripts": {"test": "node --test"}\n}\n',
    "pricefmt/__init__.py": "",
    "pricefmt/fmt.py": '''def format_price(cents):
    """Format an amount in cents as dollars, e.g. 1234 -> "$12.34"."""
    return f"${cents // 100}.{cents % 100}"
''',
    "web/fmt.ts": '''/** Format an amount in cents as dollars, e.g. 1234 -> "$12.34". */
export function formatPrice(cents: number): string {
  return `$${Math.floor(cents / 100)}.${String(cents % 100).padStart(2, "0")}`;
}
''',
    "tests/test_fmt.py": '''from pricefmt.fmt import format_price


def test_simple():
    assert format_price(1234) == "$12.34"
''',
}

# ---- the tasks: goal, hidden files, check commands, reference solution -----------------------
# solution: {path: (old, new)} edits an existing file, {path: text} writes a whole file.
TASKS: list[dict] = [
    {"id": "py-bugfix", "lang": "Python", "kind": "bug fix", "repo": PY_REPO,
     "goal": "Pagination is broken: paginate(items, 1, 2) should return the first two items, "
             "but it skips them. Fix the bug.",
     "hidden": {"tests/test_hidden_paginate.py": '''from inventory.store import paginate


def test_pages():
    items = [1, 2, 3, 4, 5]
    assert paginate(items, 1, 2) == [1, 2]
    assert paginate(items, 3, 2) == [5]
    assert paginate(items, 4, 2) == []
'''},
     "checks": [PY + ["tests"]],
     "solution": {"inventory/store.py": ("start = page * size", "start = (page - 1) * size")}},

    {"id": "py-feature", "lang": "Python", "kind": "feature", "repo": PY_REPO,
     "goal": "Add a method Inventory.restock(threshold, amount) in inventory/store.py: it adds "
             "`amount` to every item whose quantity is below `threshold`, and returns the sorted "
             "list of the names it restocked.",
     "hidden": {"tests/test_hidden_restock.py": '''from inventory.store import Inventory


def test_restock():
    inv = Inventory()
    inv.add("b", 1)
    inv.add("a", 0)
    inv.add("c", 9)
    assert inv.restock(5, 10) == ["a", "b"]
    assert inv.stock == {"a": 10, "b": 11, "c": 9}
'''},
     "checks": [PY + ["tests"]],
     "solution": {"inventory/store.py": ("        self.stock[name] -= qty\n", '''        self.stock[name] -= qty

    def restock(self, threshold, amount):
        low = sorted(n for n, q in self.stock.items() if q < threshold)
        for n in low:
            self.stock[n] += amount
        return low
''')}},

    {"id": "py-refactor", "lang": "Python", "kind": "refactor (11 files)", "repo": PY_REPO,
     "goal": "Rename the function get_qty in inventory/qty.py to quantity_of, and update every "
             "caller in the package. Don't keep the old name as an alias.",
     "hidden": {"tests/test_hidden_rename.py": '''import importlib
import pathlib

from inventory.store import Inventory


def test_renamed_everywhere():
    inv = Inventory()
    inv.add("x", 4)
    for i in range(10):
        mod = importlib.import_module(f"inventory.reports.r{i}")
        assert getattr(mod, f"report_{i}")(inv, "x") == f"r{i}: x=4"
    src = "".join(p.read_text() for p in pathlib.Path("inventory").rglob("*.py"))
    assert "get_qty" not in src and "def quantity_of" in src
'''},
     "checks": [PY + ["tests"]],
     "solution": {"inventory/qty.py": ("def get_qty", "def quantity_of"),
                  **{f"inventory/reports/r{i}.py": ("get_qty", "quantity_of") for i in range(10)}}},

    {"id": "py-tests", "lang": "Python", "kind": "test writing", "repo": PY_REPO,
     "goal": "Write unit tests for split() in inventory/money.py, in a new file tests/test_money.py. "
             "Cover an even split, a split with a remainder, and an invalid n. Don't change "
             "inventory/money.py.",
     # the real money.py is put back, then the agent's tests must pass on it and catch 2 bugs
     "hidden": {"inventory/money.py": PY_REPO["inventory/money.py"], "check_mutants.py": '''"""The agent's tests must pass on the real code and fail on each broken version."""
import pathlib
import subprocess
import sys

src = pathlib.Path("inventory/money.py")
good = src.read_text()
run = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/test_money.py"]
if subprocess.run(run).returncode != 0:
    sys.exit("tests fail on the real code")
mutants = [good.replace("[base + 1] * extra + [base] * (n - extra)", "[base] * n"),
           good.replace("if n <= 0:", "if n < 0:")]
try:
    for m in mutants:
        assert m != good
        src.write_text(m)
        if subprocess.run(run).returncode == 0:
            sys.exit("a broken split() was not caught")
finally:
    src.write_text(good)
'''},
     "checks": [[sys.executable, "check_mutants.py"]],
     "solution": {"tests/test_money.py": '''import pytest

from inventory.money import split


def test_even():
    assert split(9, 3) == [3, 3, 3]


def test_remainder():
    assert split(10, 3) == [4, 3, 3]


def test_invalid_n():
    with pytest.raises(ValueError):
        split(10, 0)
'''}},

    {"id": "py-migration", "lang": "Python", "kind": "dependency migration", "repo": PY_REPO,
     "goal": "inventory/cli.py uses the deprecated optparse module. Migrate it to argparse, "
             "keeping the same options, defaults, output and main(argv) function.",
     "hidden": {"tests/test_hidden_cli.py": '''import pathlib

import pytest

from inventory import cli


def test_cli(capsys):
    assert cli.main(["--name", "pear", "--qty", "3"]) == 0
    assert capsys.readouterr().out.strip() == "pear: 3"
    assert cli.main(["--name", "fig"]) == 0
    assert capsys.readouterr().out.strip() == "fig: 1"
    with pytest.raises(SystemExit):
        cli.main([])
    src = pathlib.Path("inventory/cli.py").read_text()
    assert "optparse" not in src and "argparse" in src
'''},
     "checks": [PY + ["tests"]],
     "solution": {"inventory/cli.py": '''"""Command line: python -m inventory.cli --name apple --qty 3"""
import argparse

from inventory.store import Inventory


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--name", required=True, help="item name")
    parser.add_argument("--qty", type=int, default=1, help="how many to add")
    opts = parser.parse_args(argv)
    inv = Inventory()
    inv.add(opts.name, opts.qty)
    print(f"{opts.name}: {inv.stock[opts.name]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''}},

    {"id": "ts-bugfix", "lang": "TypeScript", "kind": "bug fix", "repo": TS_REPO,
     "goal": "total() in src/cart.ts gives the wrong answer when an item's qty is more than 1. "
             "Fix it.",
     "hidden": {"test/hidden.test.ts": '''import { test } from "node:test";
import assert from "node:assert/strict";
import { total } from "../src/cart.ts";

test("qty counts", () => assert.equal(total([
  { name: "a", price: 250, qty: 2 }, { name: "b", price: 100, qty: 1 }]), 600));
'''},
     "checks": [NODE],
     "solution": {"src/cart.ts": ("sum + i.price", "sum + i.price * i.qty")}},

    {"id": "ts-feature", "lang": "TypeScript", "kind": "feature", "repo": TS_REPO,
     "goal": 'Add and export applyDiscount(items: Item[], code: string): number in src/cart.ts. '
             'It returns the cart total in cents after the discount: the code "SAVE10" takes 10% '
             "off, rounded down to whole cents; any other code gives no discount.",
     "hidden": {"test/hidden.test.ts": '''import { test } from "node:test";
import assert from "node:assert/strict";
import { applyDiscount } from "../src/cart.ts";

const cart = [{ name: "a", price: 999, qty: 1 }];
test("SAVE10", () => assert.equal(applyDiscount(cart, "SAVE10"), 899));
test("unknown code", () => assert.equal(applyDiscount(cart, "NOPE"), 999));
'''},
     "checks": [NODE],
     "solution": {"src/cart.ts": ("/** Total price", '''export function applyDiscount(items: Item[], code: string): number {
  const t = total(items);
  return code === "SAVE10" ? Math.floor(t * 0.9) : t;
}

/** Total price''')}},

    {"id": "go-bugfix", "lang": "Go", "kind": "bug fix", "repo": GO_REPO,
     "goal": "Median returns the wrong value for an even number of items: "
             "Median([]float64{1, 2, 3, 4}) should be 2.5. Fix it.",
     # A hidden Go test needs a name the agent won't pick: Go refuses two functions with the same
     # name in one package, so an agent adding its own TestMedianEven would fail the build.
     "hidden": {"hidden_test.go": '''package stats

import "testing"

func TestHiddenMedianEven(t *testing.T) {
	if got := Median([]float64{4, 1, 3, 2}); got != 2.5 {
		t.Fatalf("got %v", got)
	}
}
'''},
     "checks": [GO],
     "solution": {"stats.go": ("\treturn s[len(s)/2]", "\tif len(s)%2 == 0 {\n"
                               "\t\treturn (s[len(s)/2-1] + s[len(s)/2]) / 2\n\t}\n\treturn s[len(s)/2]")}},

    {"id": "mixed-bugfix", "lang": "Python + TypeScript", "kind": "bug fix (2 languages)",
     "repo": MIXED_REPO,
     "goal": "The Python format_price (pricefmt/fmt.py) and the TypeScript formatPrice (web/fmt.ts) "
             "must give the same string for every amount, the way the TypeScript one does: 105 cents "
             'is "$1.05". Make them agree.',
     "hidden": {"tests/test_hidden_fmt.py": '''from pricefmt.fmt import format_price


def test_small_cents():
    assert [format_price(c) for c in (105, 5, 1200)] == ["$1.05", "$0.05", "$12.00"]
''', "web/hidden.test.ts": '''import { test } from "node:test";
import assert from "node:assert/strict";
import { formatPrice } from "./fmt.ts";

test("same as python", () => assert.deepEqual([105, 5, 1200].map(formatPrice), ["$1.05", "$0.05", "$12.00"]));
'''},
     "checks": [PY + ["tests"], NODE],
     "solution": {"pricefmt/fmt.py": ("{cents % 100}", "{cents % 100:02d}")}},
]


def write_files(root: Path, files: dict) -> None:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="\n")


def build(task: dict, root: Path) -> None:
    """A fresh git repo with the task's starting files and FORGE settings (one commit)."""
    write_files(root, task["repo"])
    write_files(root, {".forge/settings.json": json.dumps(SETTINGS, indent=2),
                       ".gitignore": ".forge/\n__pycache__/\n"})
    for args in (["init", "-q"], ["add", "-A"],
                 ["-c", "user.email=bench@forge", "-c", "user.name=bench", "commit", "-qm", "start"]):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def apply_solution(task: dict, root: Path) -> None:
    for rel, change in task["solution"].items():
        p = root / rel
        if isinstance(change, tuple):
            text = p.read_text(encoding="utf-8")
            assert change[0] in text, f"{rel}: reference edit no longer applies"
            p.write_text(text.replace(*change), encoding="utf-8", newline="\n")
        else:
            write_files(root, {rel: change})


def missing_tool(task: dict) -> str | None:
    """'go' or 'node' if a check needs a toolchain this machine doesn't have."""
    return next((c[0] for c in task["checks"] if c[0] in ("go", "node") and not shutil.which(c[0])), None)


def score(task: dict, root: Path) -> tuple[bool, str]:
    """Copy in the hidden tests, run every check. Pass = all exit 0."""
    write_files(root, task["hidden"])
    for cmd in task["checks"]:
        r = subprocess.run(cmd, cwd=root, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=300)
        if r.returncode:
            return False, (r.stdout + r.stderr).strip()[-400:]
    return True, ""


def run_task(task: dict, model: str, max_cost: float, timeout_s: int) -> dict:
    root = Path(tempfile.mkdtemp(prefix=f"ndv-{task['id']}-")) / "repo"
    build(task, root)
    cmd = [sys.executable, "-m", "forge.cli", "-p", task["goal"], "--output-format", "json",
           "--model", model, "--max-cost", str(max_cost), "--max-turns", "40",
           "--permission-mode", "accept-edits"]
    started = time.monotonic()
    try:
        r = subprocess.run(cmd, cwd=root, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout_s)
        out, code = r.stdout, r.returncode
    except subprocess.TimeoutExpired:
        out, code = "", -1
    result: dict = {}
    for line in reversed(out.strip().splitlines()):
        try:
            result = json.loads(line)
            break
        except json.JSONDecodeError:
            continue
    if not result and code != -1:  # FORGE never started (e.g. no API key): don't count it
        raise RuntimeError(f"forge exited {code}: {r.stderr.strip()[-300:]}")
    passed, detail = score(task, root)
    return {"id": task["id"], "lang": task["lang"], "kind": task["kind"], "model": model,
            "passed": passed, "exit_code": code,
            "stop_reason": result.get("stop_reason", "timeout" if code == -1 else "?"),
            "cost_usd": result.get("cost_usd", 0.0), "seconds": round(time.monotonic() - started, 1),
            "detail": detail, "workdir": str(root)}


NO_PERMISSION = "\n## Without permission to run tests"


def write_report(rows: list[dict]) -> None:
    n = len(rows)
    passed = sum(r["passed"] for r in rows)
    cost = sum(r["cost_usd"] for r in rows)
    lines = ["# FORGE: NDV-Bench readiness (D4)", "",
             "A rehearsal of NDV-Bench (brief §10): fresh repos FORGE has never seen, in Python, "
             "TypeScript, Go and mixed; bug fixes, features, a refactor touching 11 files, test "
             "writing and a dependency migration. FORGE runs **fully unattended** "
             "(`forge -p … --output-format json`, accept-edits). Hidden tests are added only after "
             "FORGE finishes. Each task's hidden tests are proven fair offline: they fail on the "
             "starting repo and pass with a reference fix (`tests/unit/scripts/test_ndv_readiness.py`).",
             "", f"- Script: `scripts/ndv_readiness.py`; model `{rows[0]['model'] if rows else '?'}`.", "",
             "| Metric | Result | Target |", "|---|---|---|",
             f"| Hidden-test pass rate | **{passed}/{n} = {100 * passed / n if n else 0:.0f}%** | ≥ 65% |",
             f"| Mean cost per task | **${cost / n if n else 0:.3f}** | ≤ $0.60 |", "",
             "| Task | Language | Kind | Result | Cost | Time | Stop reason |",
             "|---|---|---|---|---|---|---|",
             *[f"| `{r['id']}` | {r['lang']} | {r['kind']} | {'✅ pass' if r['passed'] else '❌ fail'} | "
               f"${r['cost_usd']:.3f} | {r['seconds']:.0f}s | {r['stop_reason']} |" for r in rows]]
    report = ROOT / "docs" / "ndv-readiness.md"
    # The no-permission rerun was a one-off measurement; keep its section when regenerating.
    extra = report.read_text(encoding="utf-8").partition(NO_PERMISSION)[1:] if report.exists() else ("", "")
    report.write_text("\n".join(lines) + "\n" + "".join(extra), encoding="utf-8")
    print(f"{passed}/{n} passed, mean ${cost / n if n else 0:.3f} -> docs/ndv-readiness.md")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("ids", nargs="*", help="task ids (default: all)")
    ap.add_argument("--model", default="openai:gpt-5-mini")
    ap.add_argument("--max-cost", type=float, default=0.15, help="hard budget cap per task (USD)")
    ap.add_argument("--timeout", type=int, default=900, help="seconds per task")
    a = ap.parse_args()
    sys.path.insert(0, str(ROOT / "src"))
    from forge.core.dotenv import load_dotenv
    load_dotenv(ROOT / ".env")  # the FORGE subprocesses inherit these keys
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / "results.jsonl"
    rows = {r["id"]: r for r in (json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()
                                 if x.strip())} if path.exists() else {}
    for task in TASKS:
        if a.ids and task["id"] not in a.ids:
            continue
        if (tool := missing_tool(task)):
            print(f"{task['id']}: skipped, `{tool}` is not installed")
            continue
        print(f"{task['id']} ...", flush=True)
        try:
            row = run_task(task, a.model, a.max_cost, a.timeout)
        except Exception as e:  # noqa: BLE001 - one broken task must not stop the run
            print(f"  setup failed: {e}")
            continue
        rows[row["id"]] = row
        print(f"  {'PASS' if row['passed'] else 'FAIL'}, {row['stop_reason']}, ${row['cost_usd']:.3f}, "
              f"{row['seconds']:.0f}s", flush=True)
        path.write_text("".join(json.dumps(r) + "\n" for r in rows.values()), encoding="utf-8")
    order = [t["id"] for t in TASKS]
    write_report(sorted(rows.values(), key=lambda r: order.index(r["id"])))
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]  # Windows console is cp1252
    raise SystemExit(main())
