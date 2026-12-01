"""Verifier.run / feedback / markdown with a fake runtime: exact exit codes, tails and wording."""
from forge.core.types import ToolError, ToolResult
from forge.orchestrator.verify import (
    VERIFY_TIMEOUT_MS,
    CheckResult,
    Verifier,
    VerifyCommand,
    VerifyReport,
    _tail,
)


class FakeRuntime:
    def __init__(self, results):
        self.results, self.calls = list(results), []

    async def dispatch(self, calls):
        self.calls += calls
        return [self.results.pop(0)]


async def test_run_maps_each_kind_of_result():
    rt = FakeRuntime([
        ToolResult("a", True, "ok\n[exit code 0; cwd /w]", meta={"exit_code": 0}),
        ToolResult("b", False, "FAILED x\n[exit code 3; cwd /w]", ToolError("NONZERO_EXIT", "m")),
        ToolResult("c", False, "", ToolError("PERMISSION_DENIED", "not allowed here")),
        ToolResult("d", False, "no marker", ToolError("NONZERO_EXIT", "m")),
        ToolResult("e", False, "", None),
        ToolResult("f", False, "x\n[exit code -2; cwd C:\\w]", ToolError("NONZERO_EXIT", "m")),
    ])
    cmds = [VerifyCommand(n, f"cmd {n}") for n in "abcdef"]
    rep = await Verifier(cmds).run(rt)
    got = [(r.name, r.command, r.ok, r.exit_code, r.tail, r.error_code) for r in rep.results]
    assert got == [
        ("a", "cmd a", True, 0, "ok", ""),
        ("b", "cmd b", False, 3, "FAILED x", "NONZERO_EXIT"),
        ("c", "cmd c", False, None, "not allowed here", "PERMISSION_DENIED"),
        ("d", "cmd d", False, None, "no marker", "NONZERO_EXIT"),
        ("e", "cmd e", False, None, "(no output)", ""),
        ("f", "cmd f", False, -2, "x", "NONZERO_EXIT"),
    ]
    c = rt.calls[0]
    assert c.name == "Bash" and c.id.startswith("verify-") and len(c.id) == len("verify-") + 8
    assert c.arguments == {"command": "cmd a", "timeout": VERIFY_TIMEOUT_MS,
                           "description": "FORGE verification: a"}
    assert len({x.id for x in rt.calls}) == 6


async def test_ok_result_without_exit_code_meta_counts_as_zero():
    rep = await Verifier([VerifyCommand("t", "t")]).run(FakeRuntime([ToolResult("x", True, "fine")]))
    assert rep.results[0].exit_code == 0 and rep.passed


def test_tail():
    assert _tail("a\nb\nc", 2) == "b\nc"
    assert _tail("a\n\n\n") == "a"
    assert _tail("") == "(no output)" and _tail("  \n ") == "(no output)"
    assert _tail("\n".join(map(str, range(100)))).splitlines()[0] != "0"


def test_report_properties_and_text():
    ok = CheckResult("test", "pytest", True, 0, "1 passed")
    bad = CheckResult("lint", "ruff", False, 1, "E1")
    denied = CheckResult("x", "x", False, None, "no", "USER_DENIED")
    assert not VerifyReport().passed and VerifyReport([ok]).passed and not VerifyReport([ok, bad]).passed
    assert not VerifyReport([denied]).ran_anything and VerifyReport([denied, bad]).ran_anything
    assert VerifyReport([ok, bad]).evidence() == ["$ pytest\n1 passed\n[PASS: exit 0]", "$ ruff\nE1\n[FAIL: exit 1]"]
    assert VerifyReport([ok, bad, denied]).markdown() == (
        "**test: PASS**\n```\n$ pytest\n1 passed\n```\n"
        "**lint: FAIL**\n```\n$ ruff\nE1\n```\n"
        "**x: NOT PERMITTED**\n```\n$ x\nno\n```")
    assert VerifyReport().markdown().startswith("No verification commands found")
    assert Verifier.feedback(VerifyReport([ok, bad, denied, CheckResult("p", "p", False, None, "pd", "PERMISSION_DENIED")])) == (
        "[FORGE automatic verification] These checks FAILED after your changes:\n\n$ ruff\nE1\n\n"
        "Find and fix the cause (do not weaken or delete tests), then finish. "
        "The checks will run again automatically.")
    assert Verifier([], max_rounds=5).max_rounds == 5 and Verifier([]).max_rounds == 3
