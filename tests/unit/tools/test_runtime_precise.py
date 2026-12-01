"""ToolRuntime with fake tools, policy, hooks and shell: every branch of the dispatch chokepoint."""
import asyncio
import errno

import pytest

from forge.core.types import Decision, ToolCall, ToolError, ToolResult
from forge.policy.interface import Verdict
from forge.tools import runtime as rtmod
from forge.tools.interface import Tool, ToolContext, ToolRegistry
from forge.tools.runtime import MAX_RESULT_CHARS, ToolRuntime, summarize_call


class Echo(Tool):
    name, description, concurrency_safe = "Echo", "echo", True
    input_schema = {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}

    async def run(self, args, ctx, call_id):
        await asyncio.sleep(0)
        return self.ok(call_id, args["text"])


class Writer(Echo):
    name, concurrency_safe = "Writer", False


class Slow(Echo):
    name = "Bash"
    finish_with: ToolResult | None = None

    async def run(self, args, ctx, call_id):
        while not getattr(ctx.shell, "interrupted", False):
            await asyncio.sleep(0.01)
        return self.finish_with or self.ok(call_id, "partial output")


class Hang(Echo):
    name = "Hang"

    async def run(self, args, ctx, call_id):
        await asyncio.sleep(60)


class Crash(Echo):
    name = "Crash"
    exc: BaseException = RuntimeError("boom")

    async def run(self, args, ctx, call_id):
        raise self.exc


class Policy:
    def __init__(self, decision=Decision.ALLOW, reason="r"):
        self.decision, self.reason, self.session = decision, reason, []

    def check(self, tool, args):
        return Verdict(self.decision, self.reason)

    def allow_for_session(self, tool, args):
        self.session.append((tool, args))


class Hooks:
    def __init__(self, pre=(False, ""), post=(False, "")):
        self.pre, self.post, self.seen = pre, post, []

    async def fire(self, event, payload):
        self.seen.append((event, payload))
        return self.pre if event == "PreToolUse" else self.post


class Shell:
    interrupted = False

    async def interrupt(self):
        self.interrupted = True


def make(tmp_path, tools=(Echo(), Writer()), policy=None, reply="yes", hooks=None, shell=None):
    asked, events = [], []

    async def ask(name, reason, args):
        asked.append((name, reason, args))
        return reply
    ctx = ToolContext(tmp_path, None, shell=shell)
    rt = ToolRuntime(ToolRegistry(list(tools)), policy or Policy(), ctx, ask, events.append, hooks)
    return rt, asked, events


def call(name="Echo", cid="c1", **args):
    return ToolCall(cid, name, args or {"text": "hi"})


def test_summarize_call():
    assert summarize_call("Bash", {"command": "ls", "file_path": "x"}) == "Bash(ls)"
    assert summarize_call("Read", {"file_path": "a.py"}) == "Read(a.py)"
    for key in ("pattern", "url", "path", "bash_id"):
        assert summarize_call("T", {key: "v"}) == "T(v)"
    assert summarize_call("T", {"other": 1}) == "T"
    assert summarize_call("T", {"command": "x" * 500}) == "T(" + "x" * 200 + ")"


async def test_ok_call_emits_start_and_end(tmp_path):
    rt, asked, ev = make(tmp_path)
    (r,) = await rt.dispatch([call()])
    assert (r.call_id, r.ok, r.content) == ("c1", True, "hi") and not asked
    assert ev[0] == {"type": "tool_start", "id": "c1", "name": "Echo", "args": {"text": "hi"}, "summary": "Echo"}
    assert ev[1] == {"type": "tool_end", "id": "c1", "name": "Echo", "ok": True, "error": None, "preview": "hi"}
    assert len(rt.timings_ms) == 1


async def test_unknown_tool_and_invalid_input(tmp_path):
    rt, _, ev = make(tmp_path)
    (r,) = await rt.dispatch([call("Nope")])
    assert (r.ok, r.error.code, r.error.message) == (False, "UNKNOWN_TOOL", "There is no tool named Nope.")
    assert r.error.hint == "Available tools: Echo, Writer"
    assert ev[-1]["error"] == "UNKNOWN_TOOL" and ev[-1]["preview"] == "There is no tool named Nope."
    (r,) = await rt.dispatch([ToolCall("c2", "Echo", {"text": 5})])
    assert (r.error.code, r.error.message) == ("INVALID_INPUT", "text: 5 is not of type 'string'")
    assert r.error.hint.startswith("Fix the arguments to match the schema: {")
    (r,) = await rt.dispatch([ToolCall("c3", "Echo", {})])
    assert r.error.message.startswith("(root): ")
    assert rt.timings_ms == []


async def test_policy_deny_ask_always(tmp_path):
    rt, asked, _ = make(tmp_path, policy=Policy(Decision.DENY, "nope"))
    (r,) = await rt.dispatch([call()])
    assert (r.error.code, r.error.message) == ("PERMISSION_DENIED", "nope") and not asked
    assert r.error.hint.startswith("This action is blocked by policy. Do not retry it")

    pol = Policy(Decision.ASK, "why")
    rt, asked, _ = make(tmp_path, policy=pol, reply="no")
    (r,) = await rt.dispatch([call()])
    assert asked == [("Echo", "why", {"text": "hi"})]
    assert (r.error.code, r.error.message) == ("USER_DENIED", "The user declined this action.")
    assert r.error.hint == "Do not retry it. Ask the user how they want to proceed."
    assert pol.session == []

    rt, _, _ = make(tmp_path, policy=pol, reply="always")
    assert (await rt.dispatch([call()]))[0].ok and pol.session == [("Echo", {"text": "hi"})]
    rt, _, _ = make(tmp_path, policy=Policy(Decision.ASK), reply="yes")
    assert (await rt.dispatch([call()]))[0].ok and len(pol.session) == 1


async def test_hooks(tmp_path):
    h = Hooks(pre=(True, "use ruff"))
    rt, _, _ = make(tmp_path, hooks=h)
    (r,) = await rt.dispatch([call()])
    assert (r.error.code, r.error.message) == ("HOOK_BLOCKED", "use ruff")
    assert r.error.hint == "Adjust the action according to the hook's feedback."
    assert h.seen == [("PreToolUse", {"tool_name": "Echo", "tool_input": {"text": "hi"}})]
    rt, _, _ = make(tmp_path, hooks=Hooks(pre=(True, "")))
    assert (await rt.dispatch([call()]))[0].error.message == "Blocked by a PreToolUse hook."

    h = Hooks(post=(True, "formatted"))
    rt, _, _ = make(tmp_path, hooks=h)
    (r,) = await rt.dispatch([call()])
    assert r.ok and r.content == "hi\n[PostToolUse hook feedback]\nformatted"
    assert h.seen[1] == ("PostToolUse", {"tool_name": "Echo", "tool_input": {"text": "hi"}, "tool_response": "hi"})
    rt, _, _ = make(tmp_path, hooks=Hooks(post=(True, "")))
    assert (await rt.dispatch([call()]))[0].content == "hi"
    rt, _, _ = make(tmp_path, hooks=Hooks(post=(False, "ignored")))
    assert (await rt.dispatch([call()]))[0].content == "hi"
    h = Hooks(post=(True, "x"))
    rt, _, _ = make(tmp_path, hooks=h, policy=Policy(Decision.DENY))
    await rt.dispatch([call()])
    assert h.seen == [] or all(e != "PostToolUse" for e, _ in h.seen)


async def test_crashes_and_disk_full(tmp_path):
    crash = Crash()
    rt, _, _ = make(tmp_path, tools=[crash])
    (r,) = await rt.dispatch([call("Crash")])
    assert (r.error.code, r.error.message) == ("TOOL_CRASHED", "RuntimeError: boom")
    assert r.error.hint == "This is an internal error in the tool. Try a different approach."
    crash.exc = OSError(errno.ENOSPC, "No space")
    (r,) = await rt.dispatch([call("Crash")])
    assert r.error.code == "DISK_FULL" and r.error.message.startswith("No space left on the device: ")
    assert r.error.hint == "Nothing was changed. Tell the user the disk is full; do not retry."
    crash.exc = OSError(errno.EACCES, "denied")
    (r,) = await rt.dispatch([call("Crash")])
    assert (r.error.code, r.error.message) == ("TOOL_CRASHED", "PermissionError: [Errno 13] denied")


async def test_truncation(tmp_path):
    rt, _, ev = make(tmp_path)
    exact = "a" * MAX_RESULT_CHARS
    (r,) = await rt.dispatch([call(text=exact)])
    assert r.content == exact and not r.truncated and r.full_output_ref is None
    big = "h" * 20_000 + "m" * 30_000 + "t" * 20_000
    (r,) = await rt.dispatch([call(cid="big", text=big)])
    path = tmp_path / ".forge" / "outputs" / "big.txt"
    assert r.truncated and r.full_output_ref == str(path) and path.read_text() == big
    half = MAX_RESULT_CHARS // 2
    assert r.content == ("h" * half + f"\n\n[... {len(big) - MAX_RESULT_CHARS} characters omitted. Full output "
                         f"saved to {path}; use Read with offset/limit to see it ...]\n\n" + "t" * half)
    assert len(ev[-1]["preview"]) == 300


async def test_batching(tmp_path):
    rt, _, _ = make(tmp_path)
    E, W = (lambda i: call("Echo", f"e{i}")), (lambda i: call("Writer", f"w{i}"))
    ids = lambda bs: [[c.id for c in b] for b in bs]  # noqa: E731
    assert ids(rt._batches([E(1), E(2), W(1), E(3), W(2), W(3), E(4), E(5)])) == \
        [["e1", "e2"], ["w1"], ["e3"], ["w2"], ["w3"], ["e4", "e5"]]
    assert ids(rt._batches([call("Nope", "n"), E(1)])) == [["n"], ["e1"]]
    assert ids(rt._batches([E(1), call("Nope", "n")])) == [["e1"], ["n"]]
    rs = await rt.dispatch([E(1), E(2), W(1)])
    assert [r.call_id for r in rs] == ["e1", "e2", "w1"] and all(r.ok for r in rs)


async def test_cancel_before_a_batch_marks_every_call(tmp_path):
    rt, _, ev = make(tmp_path)
    rt.ctx.cancel_event.set()
    rs = await rt.dispatch([call(cid="a"), call(cid="b"), call("Writer", "c")])
    assert [(r.call_id, r.error.code) for r in rs] == [("a", "INTERRUPTED"), ("b", "INTERRUPTED"), ("c", "INTERRUPTED")]
    assert rs[0].error.message == "Not run: the user interrupted."
    assert rs[0].error.hint == "Wait for the user's next instruction."
    assert ev == []


async def _interrupt_soon(rt):
    await asyncio.sleep(0.05)
    rt.ctx.cancel_event.set()


async def test_esc_during_bash_keeps_partial_output(tmp_path):
    shell = Shell()
    rt, _, _ = make(tmp_path, tools=[Slow()], shell=shell)
    (r, _) = await asyncio.gather(rt.dispatch([call("Bash")]), _interrupt_soon(rt))
    r = r[0]
    assert shell.interrupted and (r.ok, r.content) == (False, "partial output")
    assert (r.error.code, r.error.message) == ("INTERRUPTED", "The user interrupted this action.")
    assert r.error.hint == "Wait for the user's next instruction."


async def test_esc_during_bash_keeps_the_tools_own_error(tmp_path):
    slow = Slow()
    slow.finish_with = ToolResult("c1", False, "out", ToolError("NONZERO_EXIT", "exit 130"))
    rt, _, _ = make(tmp_path, tools=[slow], shell=Shell())
    (r, _) = await asyncio.gather(rt.dispatch([call("Bash")]), _interrupt_soon(rt))
    assert r[0].error.code == "NONZERO_EXIT"


async def test_esc_during_other_tool_cancels_it(tmp_path):
    rt, _, _ = make(tmp_path, tools=[Hang()], shell=Shell())
    (r, _) = await asyncio.wait_for(asyncio.gather(rt.dispatch([call("Hang")]), _interrupt_soon(rt)), 5)
    assert (r[0].error.code, r[0].error.message) == ("INTERRUPTED", "Not run: the user interrupted.")
    assert not rt.ctx.shell.interrupted


async def test_esc_when_bash_does_not_stop_in_time(tmp_path, monkeypatch):
    class Stuck(Slow):
        async def run(self, args, ctx, call_id):
            await asyncio.sleep(60)
    real = asyncio.wait_for

    async def quick(aw, timeout):
        assert timeout == 5
        return await real(aw, 0.05)
    monkeypatch.setattr(rtmod.asyncio, "wait_for", quick)
    rt, _, _ = make(tmp_path, tools=[Stuck()], shell=Shell())
    (r, _) = await asyncio.gather(rt.dispatch([call("Bash")]), _interrupt_soon(rt))
    assert r[0].error.code == "INTERRUPTED" and r[0].error.message == "Not run: the user interrupted."


@pytest.mark.parametrize("n", [1, 3])
async def test_no_shell_means_plain_cancel(tmp_path, n):
    rt, _, _ = make(tmp_path, tools=[Hang()], shell=None)
    rs, _ = await asyncio.gather(rt.dispatch([call("Hang", f"h{i}") for i in range(n)]), _interrupt_soon(rt))
    assert [r.error.code for r in rs] == ["INTERRUPTED"] * n
