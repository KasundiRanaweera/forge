"""HookRunner logic with a fake process runner: matching, blocking, feedback and error text."""
import json

import pytest

from forge.policy.hooks import (
    BLOCK_EXIT,
    BLOCKING_EVENTS,
    DEFAULT_TIMEOUT_S,
    EVENTS,
    HookRunner,
    _matches,
)


def runner(config, replies, tmp_path):
    events, seen = [], []
    h = HookRunner(config, tmp_path, "sid", events.append)

    async def fake_exec(command, data, limit):
        seen.append((command, json.loads(data), limit))
        return replies[command]
    h._exec = fake_exec
    return h, events, seen


def group(*cmds, matcher=None, **extra):
    g = {"hooks": [{"type": "command", "command": c, **extra} for c in cmds]}
    if matcher is not None:
        g["matcher"] = matcher
    return g


def test_constants():
    assert EVENTS == ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PreCompact", "Stop",
                      "SubagentStop")
    assert BLOCKING_EVENTS == set(EVENTS) - {"SessionStart"}
    assert (BLOCK_EXIT, DEFAULT_TIMEOUT_S) == (2, 60)


@pytest.mark.parametrize("matcher, tool, ok", [
    (None, "Bash", True), ("", "Bash", True), ("*", "Bash", True), ("Bash", None, True),
    ("Bash", "Bash", True), ("Bash|Edit", "Edit", True), ("Bas", "Bash", False), ("Edit", "Bash", False),
    ("mcp__.*", "mcp__gh__x", True), ("[", "[", True), ("[", "Bash", False),
])
def test_matches(matcher, tool, ok):
    assert _matches(matcher, tool) is ok


def test_unknown_event_names(tmp_path):
    with pytest.raises(ValueError, match="unknown hook event\\(s\\): A, B; valid: SessionStart, "):
        HookRunner({"B": [], "A": [], "Stop": []}, tmp_path)


def test_commands_for(tmp_path):
    cfg = {"PreToolUse": [group("a", matcher="Bash"), group("b"),
                          {"hooks": [{"command": "c"}, {"type": "prompt", "command": "d"}]}]}
    h = HookRunner(cfg, tmp_path)
    assert [x["command"] for x in h.commands_for("PreToolUse", "Bash")] == ["a", "b", "c"]
    assert [x["command"] for x in h.commands_for("PreToolUse", "Edit")] == ["b", "c"]
    assert h.commands_for("Stop") == [] and h.commands_for("PreToolUse", None)[0]["command"] == "a"
    assert HookRunner({}, tmp_path).config == {} and HookRunner({}, tmp_path, "s").session_id == "s"


async def test_payload_feedback_and_errors(tmp_path):
    cfg = {"PostToolUse": [group("ok1", "fail", "ok2", "quiet", timeout=5)]}
    h, events, seen = runner(cfg, {"ok1": (0, " note1 \n", ""), "fail": (1, "", " bad " + "x" * 400),
                                   "ok2": (0, "note2", "ignored"), "quiet": (0, "  ", "")}, tmp_path)
    r = await h.run("PostToolUse", {"tool_name": "Edit", "tool_input": {"a": 1}})
    assert (r.blocked, r.feedback) == (False, "note1\nnote2\n")
    assert r.errors == ["hook `fail` failed (exit 1): " + ("bad " + "x" * 400)[:300]]
    assert seen[0] == ("ok1", {"hook_event_name": "PostToolUse", "session_id": "sid", "cwd": str(tmp_path),
                               "tool_name": "Edit", "tool_input": {"a": 1}}, 5.0)
    assert events == [{"type": "hook", "event": "PostToolUse", "command": c, "exit_code": e}
                      for c, e in (("ok1", 0), ("fail", 1), ("ok2", 0), ("quiet", 0))]


async def test_first_blocking_hook_wins(tmp_path):
    cfg = {"PreToolUse": [group("pass", "block", "never")]}
    h, events, seen = runner(cfg, {"pass": (0, "", ""), "block": (2, "out", " use ruff \n"),
                                   "never": (0, "", "")}, tmp_path)
    assert await h.fire("PreToolUse", {"tool_name": "Bash"}) == (True, "use ruff")
    assert [s[0] for s in seen] == ["pass", "block"] and seen[0][2] == float(DEFAULT_TIMEOUT_S)
    h, _, _ = runner(cfg, {"pass": (0, "", ""), "block": (2, " from stdout ", ""), "never": (0, "", "")}, tmp_path)
    assert (await h.run("PreToolUse", {})).feedback == "from stdout"
    h, _, _ = runner(cfg, {"pass": (0, "", ""), "block": (2, "", "  "), "never": (0, "", "")}, tmp_path)
    assert (await h.run("PreToolUse", {})).feedback == "blocked by hook: block"


async def test_subagent_stop_exit_2_blocks(tmp_path):
    h, _, seen = runner({"SubagentStop": [group("review")]}, {"review": (2, "", "add test evidence")}, tmp_path)
    result = await h.run("SubagentStop", {"agent_name": "explorer"})
    assert result.blocked and result.feedback == "add test evidence"
    assert seen[0][1]["hook_event_name"] == "SubagentStop"


async def test_exit_2_does_not_block_session_start(tmp_path):
    h, _, seen = runner({"SessionStart": [group("a", "b")]}, {"a": (2, "", "no"), "b": (0, "", "")}, tmp_path)
    r = await h.run("SessionStart", {})
    assert not r.blocked and r.errors == ["hook `a` failed (exit 2): no"] and len(seen) == 2


async def test_no_hooks_and_bad_event(tmp_path):
    h, events, seen = runner({}, {}, tmp_path)
    r = await h.run("Stop", {})
    assert (r.blocked, r.feedback, r.errors, events, seen) == (False, "", [], [], [])
    with pytest.raises(ValueError):
        await h.run("Nope", {})


async def test_real_exec_timeout_and_exit_code(tmp_path):
    h = HookRunner({}, tmp_path)
    assert await h._exec("exit 3", b"", 10) == (3, "", "")
    code, out, err = await h._exec("cat; echo err >&2", b"in", 10)
    assert (code, out.strip(), err.strip()) == (0, "in", "err")
    assert await h._exec("sleep 5", b"", 0.2) == (-1, "", "timed out after 0s")
