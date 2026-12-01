"""Headless frontend, exit codes, provider message conversion, pricing."""
import io
import json

from forge.core.types import Message, ToolCall, ToolError, ToolResult, Usage
from forge.interface.headless import HeadlessFrontend, exit_code_for
from forge.interface.interface import ExitCode
from forge.llm.anthropic_provider import to_anthropic
from forge.llm.openai_provider import to_openai
from forge.llm.prices import cost, price_for
from forge.orchestrator.interface import RunResult


def test_stream_json_one_event_per_line():
    out = io.StringIO()
    fe = HeadlessFrontend("stream-json", out=out)
    fe.emit({"type": "text", "text": "hi"})
    code = fe.finish(RunResult(True, "done", stop_reason="done"))
    lines = [json.loads(x) for x in out.getvalue().splitlines()]
    assert lines[0]["type"] == "text" and lines[-1]["type"] == "result" and code == ExitCode.SUCCESS


def test_json_and_text_formats():
    out = io.StringIO()
    fe = HeadlessFrontend("json", out=out)
    fe.emit({"type": "text", "text": "x"})
    fe.finish(RunResult(False, "x", stop_reason="budget"))
    assert json.loads(out.getvalue())["exit_code"] == 3
    out, err = io.StringIO(), io.StringIO()
    fe = HeadlessFrontend("text", out=out, err=err)
    fe.emit({"type": "text", "text": "hello"})
    fe.emit({"type": "tool_start", "summary": "Read(x)"})
    fe.emit({"type": "tool_end", "ok": False, "error": "PERMISSION_DENIED", "preview": "no"})
    assert out.getvalue() == "hello" and "Read(x)" in err.getvalue() and fe.denied
    fe.finish(RunResult(False, "Model provider error: Connection error.", stop_reason="provider_error"))
    assert err.getvalue().endswith(
        "forge: provider_error: Model provider error: Connection error. (exit 5)\n")


async def test_headless_never_waits():
    fe = HeadlessFrontend("json", out=io.StringIO())
    assert await fe.ask_permission("Bash", "r", {}) == "no"
    assert (await fe.review_plan("p"))[0] == "approve"
    assert (await HeadlessFrontend(auto_approve_plan=False).review_plan("p"))[0] == "reject"


def test_exit_codes():
    r = lambda reason: RunResult(False, "", stop_reason=reason)
    assert exit_code_for(r("turn"), False) == ExitCode.BUDGET_EXCEEDED
    assert exit_code_for(r("interrupted"), False) == ExitCode.INTERRUPTED
    assert exit_code_for(r("provider_error"), False) == ExitCode.PROVIDER_ERROR
    assert exit_code_for(r("plan_rejected"), True) == ExitCode.PERMISSION_DENIED
    assert exit_code_for(r("plan_rejected"), False) == ExitCode.VERIFICATION_FAILED


HISTORY = [
    Message("user", "fix it"),
    Message("assistant", "looking", tool_calls=[ToolCall("t1", "Read", {"file_path": "a"}),
                                                ToolCall("t2", "Read", {"file_path": "b"})]),
    Message("tool", tool_result=ToolResult("t1", True, "A")),
    Message("tool", tool_result=ToolResult("t2", False, error=ToolError("NOT_FOUND", "no b", "use Glob"))),
]


def test_anthropic_groups_tool_results_and_sets_cache_breakpoint():
    msgs = to_anthropic(HISTORY)
    assert [m["role"] for m in msgs] == ["user", "assistant", "user"]
    results = msgs[2]["content"]
    assert [b["tool_use_id"] for b in results] == ["t1", "t2"] and results[1]["is_error"]
    assert "NOT_FOUND" in results[1]["content"][0]["text"]
    assert results[-1]["cache_control"] == {"type": "ephemeral"}


def test_openai_conversion():
    msgs = to_openai("sys", HISTORY)
    assert [m["role"] for m in msgs] == ["system", "user", "assistant", "tool", "tool"]
    assert json.loads(msgs[2]["tool_calls"][0]["function"]["arguments"]) == {"file_path": "a"}


def test_prices():
    assert price_for("claude-sonnet-4-5-20250929")[0] == 3.0
    assert price_for("some-new-model")[1] == 75.0  # unknown -> most expensive, cap stays safe
    assert cost("gpt-4o-mini", Usage(input_tokens=1_000_000)) == 0.15
