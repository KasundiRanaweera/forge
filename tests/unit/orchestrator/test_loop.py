"""FR-01 agent loop: tool loop, parallel calls, limits, Esc interrupt, structured errors."""
import asyncio
import time
from pathlib import Path

from forge.core.types import Limits, PermissionMode, Usage
from forge.llm.fake import ScriptedProvider, Turn
from forge.llm.interface import ProviderError


async def test_model_tool_observation_loop(make_agent, ws):
    p = ScriptedProvider([
        Turn("Let me look.", [("Read", {"file_path": "src/app.py"})]),
        Turn("", [("Edit", {"file_path": "src/app.py", "old_string": "a + b", "new_string": "a + b  # sum"})]),
        Turn("Done: added a comment."),
    ])
    agent, fe = make_agent(p)
    r = await agent.loop.run("comment the add function")
    assert r.success and r.stop_reason == "done" and "Done" in r.summary
    assert "# sum" in (ws / "src/app.py").read_text()
    # the second request contains the tool result of the first
    assert p.requests[1][-1].tool_result.content.startswith("     1\tdef add")
    assert [e["name"] for e in fe.of("tool_start")] == ["Read", "Edit"]


async def test_parallel_read_only_calls_run_concurrently(make_agent, ws):
    for i in range(4):
        (ws / f"f{i}.txt").write_text(str(i))
    p = ScriptedProvider([Turn("", [("Bash", {"command": "true"})] + [("Read", {"file_path": f"f{i}.txt"}) for i in range(4)]),
                          Turn("ok")])
    agent, _ = make_agent(p)
    batches = agent.loop.runtime._batches(
        [type("C", (), {"name": n, "id": n})() for n in ["Read", "Grep", "Edit", "Read", "Glob"]])
    assert [len(b) for b in batches] == [2, 1, 2]

    import forge.tools.file_tools as ft
    orig = ft.ReadTool.run

    async def slow(self, args, ctx, cid):
        await asyncio.sleep(0.3)
        return await orig(self, args, ctx, cid)

    ft.ReadTool.run = slow
    try:
        t = time.monotonic()
        r = await agent.loop.run("read all")
        assert r.success and time.monotonic() - t < 0.9  # 4 x 0.3 s would be 1.2 s sequential
    finally:
        ft.ReadTool.run = orig
    results = [m.tool_result for m in agent.loop.history if m.role == "tool"]
    assert [r.content.split("\t")[-1] for r in results[1:]] == ["0", "1", "2", "3"]  # order kept


async def test_structured_errors_reach_the_model(make_agent):
    p = ScriptedProvider([Turn("", [("Nope", {}), ("Read", {"wrong": 1}), ("Read", {"file_path": "x"})]),
                          Turn("ok")])
    agent, _ = make_agent(p)
    await agent.loop.run("go")
    codes = [m.tool_result.error.code for m in agent.loop.history if m.role == "tool"]
    assert codes == ["UNKNOWN_TOOL", "INVALID_INPUT", "NOT_FOUND"]
    assert all(m.tool_result.error.hint for m in agent.loop.history if m.role == "tool")


async def test_turn_limit(make_agent):
    p = ScriptedProvider([Turn("", [("LS", {})])] * 10)
    agent, _ = make_agent(p, limits=Limits(max_turns=3))
    r = await agent.loop.run("loop forever")
    assert r.stop_reason == "turn" and agent.loop.turns == 3


async def test_dollar_cap_stops_before_overspending(make_agent):
    pricey = Usage(input_tokens=50_000, output_tokens=5_000)  # ~$0.225 per turn at Sonnet prices
    p = ScriptedProvider([Turn("", [("LS", {})], usage=pricey)] * 10)
    agent, _ = make_agent(p, limits=Limits(max_cost_usd=0.60))
    r = await agent.loop.run("spend")
    assert r.stop_reason == "budget" and agent.loop.usage.cost_usd <= 0.60


async def test_token_limit(make_agent):
    p = ScriptedProvider([Turn("", [("LS", {})], usage=Usage(input_tokens=600, output_tokens=0))] * 5)
    agent, _ = make_agent(p, limits=Limits(max_tokens=1000))
    assert (await agent.loop.run("x")).stop_reason == "token"


async def test_esc_during_streaming(make_agent):
    p = ScriptedProvider([Turn("partial answer that is long", [("LS", {})], delay_s=5), Turn("next")])
    agent, _ = make_agent(p)
    task = asyncio.ensure_future(agent.loop.run("go"))
    await asyncio.sleep(0.2)
    agent.loop.interrupt()
    r = await asyncio.wait_for(task, 2)
    assert r.stop_reason == "interrupted"
    last = agent.loop.history[-1]
    assert last.role == "assistant" and not last.tool_calls and "[interrupted by user]" in last.content
    assert (await agent.loop.run("continue")).success  # history still valid


async def test_esc_during_bash_leaves_shell_and_history_consistent(make_agent, ws):
    p = ScriptedProvider([Turn("", [("Bash", {"command": "cd src"})]),
                          Turn("", [("Bash", {"command": "sleep 30"}), ("LS", {})]),
                          Turn("", [("Bash", {"command": "echo ok"})]), Turn("ok")])
    agent, _ = make_agent(p, mode=PermissionMode.ASK)
    task = asyncio.ensure_future(agent.loop.run("go"))
    await asyncio.sleep(1.5)
    agent.loop.interrupt()
    r = await asyncio.wait_for(task, 8)
    assert r.stop_reason == "interrupted"
    tool_msgs = [m.tool_result for m in agent.loop.history if m.role == "tool"]
    assert tool_msgs[0].ok  # cd src completed before Esc
    assert [t.error.code for t in tool_msgs[1:]] == ["INTERRUPTED", "INTERRUPTED"]  # every call answered
    await agent.loop.run("continue")
    last = [m.tool_result for m in agent.loop.history if m.role == "tool"][-1]
    assert last.ok and Path(agent.shell.cwd).samefile(ws / "src")  # shell survived with its cwd


async def test_provider_error_stops_cleanly(make_agent):
    class Broken(ScriptedProvider):
        async def stream(self, *a, **k):
            raise ProviderError("overloaded", 529, True)
            yield  # pragma: no cover

    agent, fe = make_agent(Broken([]))
    r = await agent.loop.run("x")
    assert r.stop_reason == "provider_error" and fe.of("error")


async def test_permission_denied_by_user(make_agent, ws):
    from tests.conftest import RecordingFrontend
    fe = RecordingFrontend(permission="no")
    p = ScriptedProvider([Turn("", [("Write", {"file_path": "x.txt", "content": "x"})]), Turn("ok")])
    agent, _ = make_agent(p, mode=PermissionMode.ASK, frontend=fe)
    await agent.loop.run("write")
    assert fe.asked and not (ws / "x.txt").exists()
    assert agent.loop.history[-2].tool_result.error.code == "USER_DENIED"


async def test_always_allow_answer_is_remembered(make_agent, ws):
    from tests.conftest import RecordingFrontend
    fe = RecordingFrontend(permission="always")
    cmd = {"command": "echo hi > out.txt"}
    p = ScriptedProvider([Turn("", [("Bash", cmd)]), Turn("", [("Bash", {"command": "touch y"})]), Turn("ok")])
    agent, _ = make_agent(p, mode=PermissionMode.ASK, frontend=fe)
    await agent.loop.run("x")
    assert len(fe.asked) == 2  # 'touch y' is a different command, so it is asked again


async def test_large_output_truncated_with_full_copy(make_agent, ws):
    (ws / "big.txt").write_text("\n".join(f"line {i}" for i in range(20_000)))
    p = ScriptedProvider([Turn("", [("Read", {"file_path": "big.txt", "limit": 20000})]), Turn("ok")])
    agent, _ = make_agent(p)
    await agent.loop.run("x")
    r = agent.loop.history[-2].tool_result
    assert r.truncated and "characters omitted" in r.content
    assert "line 19999" in Path(r.full_output_ref).read_text()


async def test_tool_crash_becomes_structured_error(make_agent):
    import forge.tools.file_tools as ft
    orig = ft.LSTool.run

    async def boom(self, args, ctx, cid):
        raise RuntimeError("kaboom")

    ft.LSTool.run = boom
    try:
        agent, _ = make_agent(ScriptedProvider([Turn("", [("LS", {})]), Turn("ok")]))
        await agent.loop.run("x")
        assert agent.loop.history[-2].tool_result.error.code == "TOOL_CRASHED"
    finally:
        ft.LSTool.run = orig


async def test_usage_and_cache_rate_reported(make_agent):
    p = ScriptedProvider([Turn("hi", usage=Usage(input_tokens=400, output_tokens=10, cache_read_tokens=600))])
    agent, fe = make_agent(p)
    await agent.loop.run("x")
    u = fe.of("usage")[-1]
    assert u["cache_hit_rate"] == 0.6 and u["cost_usd"] > 0
