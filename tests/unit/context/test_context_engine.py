"""FR-08: exact counting, auto-compaction at the threshold keeping goal/plan/decisions/errors."""
import pytest

from forge.context.engine import SUMMARY_TAG, ContextEngine, estimate_tokens, safe_cut, window_for
from forge.core.types import Message, ToolCall, ToolError, ToolResult
from forge.llm.fake import ScriptedProvider, Turn


def test_windows():
    assert window_for("claude-sonnet-4-5-20250929") == 200_000
    assert window_for("gpt-4o-mini") == 128_000 and window_for("gpt-4.1") > 1_000_000
    assert window_for("mystery") == 128_000
    with pytest.raises(ValueError):
        ContextEngine(None, "x", threshold=1.5)


def round_(i, ok=True, tool="Edit", target="a.py"):
    call = ToolCall(f"c{i}", tool, {"file_path": target})
    res = ToolResult(f"c{i}", ok, "fine" if ok else "", None if ok else ToolError("NO_MATCH", "nope", "h"))
    return [Message("assistant", f"step {i}", [call]), Message("tool", tool_result=res)]


def test_safe_cut_never_splits_call_and_result():
    h = [Message("user", "goal")] + sum((round_(i) for i in range(6)), [])
    cut = safe_cut(h, 2)
    assert h[cut].role == "assistant" and h[cut - 1].role == "tool"
    assert safe_cut(h[:3], 4) == 0


class Holder:  # minimal stand-in for AgentLoop
    def __init__(self, history, session):
        self.history, self.session = history, session

        class R:
            class registry:  # noqa: N801
                @staticmethod
                def schemas():
                    return []
        self.runtime = R()

    def system_prompt(self):
        return "sys"


async def test_compaction_keeps_the_facts(session):
    session.todos = [{"content": "fix parser", "status": "in_progress"}]

    class Plan:
        approved_plan = "1. fix parser\n2. add test"
    session.plan = Plan()
    h = [Message("user", "GOAL: make parser handle unicode")]
    h += round_(1, ok=False, target="parser.py")              # error never fixed -> must be kept
    h += round_(2, ok=False, target="lexer.py") + round_(3, ok=True, target="lexer.py")  # fixed -> dropped
    h += [Message("user", "also keep the old API")]
    h += sum((round_(i) for i in range(4, 10)), [])
    summariser = ScriptedProvider([Turn("- decided to use NFC normalisation")])
    ce = ContextEngine(summariser, "scripted", window=1000, keep_rounds=3)
    loop = Holder(list(h), session)
    await ce.compact(loop)
    s = loop.history[0].content
    assert s.startswith(SUMMARY_TAG) and "GOAL: make parser handle unicode" in s
    assert "also keep the old API" in s and "1. fix parser" in s and "[in_progress] fix parser" in s
    assert "NFC" in s and "parser.py" in s and "lexer.py): NO_MATCH" not in s
    assert len(loop.history) == 1 + 3 * 2  # summary + 3 kept rounds
    assert ce.compactions == 1


async def test_second_compaction_keeps_original_goal(session):
    ce = ContextEngine(ScriptedProvider([Turn("n1"), Turn("n2")]), "scripted", window=1000, keep_rounds=1)
    loop = Holder([Message("user", "ORIGINAL GOAL")] + sum((round_(i) for i in range(4)), []), session)
    await ce.compact(loop)
    loop.history += sum((round_(i) for i in range(10, 14)), [])
    await ce.compact(loop)
    assert "ORIGINAL GOAL" in loop.history[0].content and "n1" in loop.history[0].content


async def test_summariser_failure_falls_back_to_facts(session):
    class Broken(ScriptedProvider):
        async def stream(self, *a, **k):
            raise RuntimeError("down")
            yield  # pragma: no cover
    ce = ContextEngine(Broken([]), "scripted", window=1000, keep_rounds=1)
    loop = Holder([Message("user", "GOAL X")] + sum((round_(i) for i in range(3)), []), session)
    await ce.compact(loop)
    assert "GOAL X" in loop.history[0].content and "unavailable" in loop.history[0].content


async def test_auto_compaction_triggers_at_threshold_in_the_loop(make_agent, ws):
    (ws / "big.txt").write_text("some text on a line\n" * 400)  # ~8k chars per Read
    reads = [Turn("", [("Read", {"file_path": "big.txt"})]) for _ in range(8)]
    agent, fe = make_agent(ScriptedProvider(reads + [Turn("summary notes"), Turn("done")] * 3))
    agent.loop.context.window = 8000  # tiny window so it fills up quickly
    agent.loop.context.keep_rounds = 2
    r = await agent.loop.run("read it many times")
    assert fe.of("compacted") and r.success
    assert agent.loop.history[0].content.startswith(SUMMARY_TAG)
    assert estimate_tokens("", agent.loop.history, []) < 8000
    log = agent.recorder.store.path.read_text()
    assert '"type": "replace"' in log  # compaction is durable (resume sees the compacted history)
