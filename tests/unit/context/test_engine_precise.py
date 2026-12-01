"""Context engine pieces in isolation: fact extraction, the exact summary text, transcript rendering."""
from types import SimpleNamespace

import pytest

from forge.context.engine import (
    DEFAULT_WINDOW,
    SUMMARY_TAG,
    ContextEngine,
    _section,
    collect_facts,
    estimate_tokens,
    render_summary,
    render_transcript,
    safe_cut,
    window_for,
)
from forge.core.types import Message, ToolCall, ToolError, ToolResult
from forge.llm.interface import ProviderError, StreamEvent


def call(cid, name, **args):
    return Message("assistant", "", [ToolCall(cid, name, args)])


def res(cid, ok=True, code="", msg="", content=""):
    return Message("tool", tool_result=ToolResult(cid, ok, content, ToolError(code, msg) if code else None))


def session(todos=(), plan=None):
    return SimpleNamespace(todos=list(todos), plan=SimpleNamespace(approved_plan=plan))


def test_collect_facts():
    old = [
        Message("user", "fix the bug"),
        call("1", "Edit", file_path="a.py"), res("1"),
        call("2", "Edit", file_path="a.py"), res("2"),                         # listed once
        call("3", "Bash", command="pytest"), res("3", False, "NONZERO_EXIT", "1 failed"),
        call("4", "Read", file_path="b.py"), res("4", False, "NOT_FOUND", "missing"),
        call("5", "Grep", pattern="x"), res("5", False, "INTERRUPTED", "esc"),    # interrupts aren't errors
        Message("user", "also add docs"),
        call("6", "Write", file_path="c.md"), res("6", False, "NOT_READ", "read first"),
        call("7", "MultiEdit", file_path="d.py"), res("7"),
        res("orphan", False, "X", "no call"),
    ]
    kept = [call("8", "Bash", command="pytest"), res("8")]                     # fixed later -> resolved
    f = collect_facts(old, kept, session([{"content": "t", "status": "pending"}], "PLAN"))
    assert f == {
        "goal": "fix the bug", "instructions": ["also add docs"], "previous": "", "plan": "PLAN",
        "todos": [{"content": "t", "status": "pending"}], "files": ["a.py", "d.py"],
        "errors": ["Read(b.py): NOT_FOUND missing", "Write(c.md): NOT_READ read first"],
    }


def test_collect_facts_uses_the_previous_summary_goal_and_caps_errors():
    prev = f"{SUMMARY_TAG}\n## Goal\nold goal\n\n## Later user instructions\n(none)"
    old = [Message("user", prev)]
    for i in range(12):
        old += [call(str(i), "Bash", command=f"c{i}"), res(str(i), False, "E", "m")]
    f = collect_facts(old, [], SimpleNamespace())
    assert f["goal"] == "old goal" and f["previous"] == prev and f["instructions"] == []
    assert f["plan"] is None and f["todos"] == []
    assert f["errors"] == [f"Bash(c{i}): E m" for i in range(2, 12)]
    f = collect_facts([call("x", "Bash"), res("x", False, "E", "m" * 300)], [], SimpleNamespace())
    assert f["goal"] == "" and f["errors"] == ["Bash(): E " + "m" * 200]


def test_section():
    text = "## Goal\n g \n## Plan\np1\np2\n## Next\nz"
    assert _section(text, "Goal") == "g" and _section(text, "Plan") == "p1\np2"
    assert _section(text, "Next") == "z" and _section(text, "Missing") == ""
    assert _section("## Goalx\nno", "Goal") == ""


def test_render_summary_exact():
    f = {"goal": "G", "instructions": ["i1", "x" * 600], "previous": "", "plan": None,
         "todos": [{"status": "done", "content": "t1"}], "files": ["a.py"], "errors": []}
    assert render_summary(f, "N") == (
        f"{SUMMARY_TAG}\nEarlier parts of this session were compacted to save context.\n\n"
        "## Goal\nG\n\n## Later user instructions\n- i1\n- " + "x" * 500 + "\n\n"
        "## Approved plan\n(none)\n\n## To-do list\n- [done] t1\n\n"
        "## Decisions and findings\nN\n\n## Files changed so far\n- a.py\n\n"
        "## Unresolved errors\n(none)\n</session_summary>\nContinue the task from where it left off.")


def test_render_summary_carries_the_previous_summary_forward():
    prev = render_summary({"goal": "G", "instructions": ["first"], "previous": "", "plan": "P",
                           "todos": [], "files": [], "errors": ["e"]}, "old notes")
    f = {"goal": "G", "instructions": ["second"], "previous": prev, "plan": "P", "todos": [],
         "files": [], "errors": []}
    s = render_summary(f, "new notes")
    assert "## Later user instructions\n- first\n- second\n\n" in s
    assert "## Decisions and findings\nold notes\nnew notes\n\n" in s
    assert "## To-do list\n(none)" in s and "## Files changed so far\n(none)" in s
    f["instructions"] = []
    assert "## Later user instructions\n- first\n\n" in render_summary(f, "n")
    prev_none = render_summary({**f, "previous": ""}, "")
    f2 = {**f, "previous": prev_none}
    assert "## Later user instructions\n(none)\n\n" in render_summary(f2, "n")
    assert "## Decisions and findings\nn\n\n" in render_summary(f2, "n")


def test_render_transcript():
    msgs = [Message("user", "hello"), call("1", "Read", file_path="a"),
            res("1", content="body"), res("2", False, "E", "bad"),
            Message("tool"), Message("assistant", "x" * 50)]
    assert render_transcript(msgs, per_item=10) == (
        "[user] hello\n[assistant]   calls: Read({\"file_path\": \"a\"})\n[tool result] body\n"
        "[tool result] ERROR E: b\n[tool] \n[assistant] " + "x" * 10)
    assert render_transcript([Message("tool", tool_result=ToolResult("z", False))]) == "[tool result] ERROR : "
    assert render_transcript([Message("user", "abcdef")], total=3) == "def"


def test_windows_estimates_and_cuts():
    assert window_for("claude-sonnet-4-5") == 200_000 and window_for("gpt-4.1-mini") == 1_047_576
    assert window_for("gpt-4o") == 128_000 and window_for("gpt-5") == 400_000 and window_for("o3") == 200_000
    assert window_for("o4-mini") == 200_000 and window_for("scripted") == 200_000
    assert window_for("llama") == DEFAULT_WINDOW == 128_000
    h = [Message("user", "a" * 40, [ToolCall("1", "Bash", {"c": 1})], ToolResult("1", False, "b" * 8, ToolError("E", "cc")))]
    assert estimate_tokens("s" * 4, h, [{"k": 1}]) == (4 + 10 + 40 + 20 + 8 + 4 + 8 + 2) // 4
    roles = ["user", "assistant", "tool", "assistant", "tool", "assistant", "user", "assistant"]
    h = [Message(r) for r in roles]
    assert safe_cut(h, 2) == 5 and safe_cut(h, 4) == 0 and safe_cut(h, 3) == 3 and safe_cut(h, 5) == 0


@pytest.mark.parametrize("bad", [0.09, 0.96])
def test_threshold_bounds(bad):
    with pytest.raises(ValueError, match="between 0.1 and 0.95"):
        ContextEngine(None, "claude-x", threshold=bad)


def test_engine_defaults():
    e = ContextEngine("P", "claude-x")
    assert (e.window, e.threshold, e.keep_rounds, e.summariser, e.limit) == (200_000, 0.8, 4, ("P", "claude-x"), 160_000)
    assert (e.last_count, e.compactions, e.hooks) == (0, 0, None)
    assert ContextEngine("P", "m", window=1000, threshold=0.1).limit == 100
    assert ContextEngine("P", "m", threshold=0.95).limit == int(DEFAULT_WINDOW * 0.95)


class Prov:
    def __init__(self, count=None, fail=False, text=("a", " b ")):
        self._count, self.fail, self.text, self.seen = count, fail, text, []

    async def count_tokens(self, model, system, history, tools):
        if self._count is None:
            raise ProviderError("down")
        return self._count

    async def stream(self, model, system, messages, tools, max_tokens):
        self.seen.append((model, system, messages, tools, max_tokens))
        if self.fail:
            raise RuntimeError("x")
        for t in self.text:
            yield StreamEvent("text", t)
        yield StreamEvent("done")


async def test_count_and_fallback():
    e = ContextEngine(Prov(count=123), "claude-x")
    assert await e.count("s", [], []) == 123 and e.last_count == 123
    e = ContextEngine(Prov(), "claude-x")
    assert await e.count("s" * 400, [], []) == estimate_tokens("s" * 400, [], []) == e.last_count


async def test_model_notes():
    p = Prov()
    e = ContextEngine(p, "m", summariser=(p, "small"))
    assert await e._model_notes([Message("user", "hi")]) == "a b"
    model, system, msgs, tools, mx = p.seen[0]
    assert (model, tools, mx, msgs[0].content) == ("small", [], 1024, "[user] hi")
    assert system.startswith("You are compressing the history of a coding session")
    e = ContextEngine(Prov(fail=True), "m")
    assert await e._model_notes([]) == "(model summary unavailable; facts above are complete)"
