"""FR-11 hooks: 6 lifecycle events, JSON on stdin, exit code 2 blocks."""
import json
import sys

import pytest

from forge.llm.fake import ScriptedProvider, Turn
from forge.policy.hooks import EVENTS, HookRunner
from forge.policy.rules import Settings

PY = sys.executable.replace("\\", "/")


def hook(event, command, matcher=None, timeout=None):
    h = {"type": "command", "command": command}
    if timeout:
        h["timeout"] = timeout
    group = {"hooks": [h]}
    if matcher:
        group["matcher"] = matcher
    return {event: [group]}


def script(ws, name, body):
    p = ws / f"{name}.py"
    p.write_text(body)
    return f'"{PY}" {p.as_posix()}'


def test_required_and_optional_events_and_validation(ws):
    required = {"SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop", "SubagentStop"}
    assert set(EVENTS) == required | {"PreCompact"}
    with pytest.raises(ValueError):
        HookRunner({"OnSomething": []}, ws)


async def test_hook_gets_json_on_stdin(ws):
    cmd = script(ws, "dump", "import sys,pathlib; pathlib.Path('got.json').write_text(sys.stdin.read())")
    r = HookRunner(hook("PreToolUse", cmd), ws, "sid-1")
    res = await r.run("PreToolUse", {"tool_name": "Bash", "tool_input": {"command": "ls"}})
    got = json.loads((ws / "got.json").read_text())
    assert not res.blocked and got["hook_event_name"] == "PreToolUse"
    assert got["session_id"] == "sid-1" and got["tool_input"] == {"command": "ls"}


async def test_exit_2_blocks_and_other_codes_dont(ws):
    block = script(ws, "block", "import sys; sys.stderr.write('no rm please'); sys.exit(2)")
    fail = script(ws, "fail", "import sys; sys.exit(1)")
    r = await HookRunner(hook("PreToolUse", block), ws).run("PreToolUse", {"tool_name": "Bash"})
    assert r.blocked and r.feedback == "no rm please"
    r = await HookRunner(hook("PreToolUse", fail), ws).run("PreToolUse", {"tool_name": "Bash"})
    assert not r.blocked and r.errors


async def test_matcher_and_timeout(ws):
    block = script(ws, "block", "import sys; sys.exit(2)")
    runner = HookRunner(hook("PreToolUse", block, matcher="Edit|Write"), ws)
    assert not (await runner.run("PreToolUse", {"tool_name": "Bash"})).blocked
    assert (await runner.run("PreToolUse", {"tool_name": "Write"})).blocked
    slow = script(ws, "slow", "import time; time.sleep(10)")
    r = await HookRunner(hook("PreToolUse", slow, timeout=1), ws).run("PreToolUse", {})
    assert not r.blocked and "timed out" in r.errors[0]


async def test_pre_tool_use_blocks_the_tool(make_agent, ws):
    block = script(ws, "block", "import sys; sys.stderr.write('protected by policy hook'); sys.exit(2)")
    s = Settings(hooks=hook("PreToolUse", block, matcher="Write"))
    p = ScriptedProvider([Turn("", [("Write", {"file_path": "x.txt", "content": "x"})]), Turn("ok")])
    agent, _ = make_agent(p, settings=s)
    await agent.loop.run("write")
    r = agent.loop.history[-2].tool_result
    assert r.error.code == "HOOK_BLOCKED" and "protected" in r.error.message and not (ws / "x.txt").exists()


async def test_post_tool_use_feedback_reaches_model(make_agent, ws):
    fb = script(ws, "fb", "import sys; sys.stderr.write('please also update the changelog'); sys.exit(2)")
    s = Settings(hooks=hook("PostToolUse", fb))
    p = ScriptedProvider([Turn("", [("LS", {})]), Turn("ok")])
    agent, _ = make_agent(p, settings=s)
    await agent.loop.run("x")
    assert "update the changelog" in agent.loop.history[-2].tool_result.content


async def test_user_prompt_submit_can_block_or_add_context(make_agent, ws):
    block = script(ws, "b", "import sys,json; d=json.load(sys.stdin); sys.exit(2 if 'secret' in d['prompt'] else 0)")
    p = ScriptedProvider([Turn("ok")])
    agent, _ = make_agent(p, settings=Settings(hooks=hook("UserPromptSubmit", block)))
    r = await agent.loop.run("show me the secret")
    assert r.stop_reason == "prompt_blocked" and not p.requests
    add = script(ws, "a", "print('ticket JIRA-42 is relevant')")
    p2 = ScriptedProvider([Turn("ok")])
    agent2, _ = make_agent(p2, settings=Settings(hooks=hook("UserPromptSubmit", add)))
    await agent2.loop.run("fix the bug")
    assert "JIRA-42" in p2.requests[0][0].content


async def test_stop_hook_keeps_agent_working(make_agent, ws):
    once = script(ws, "once", "import sys,pathlib; f=pathlib.Path('stopped');\n"
                              "sys.exit(0) if f.exists() else (f.write_text('1'), sys.stderr.write('tests not run'), sys.exit(2))")
    p = ScriptedProvider([Turn("all done"), Turn("ran the tests, really done")])
    agent, _ = make_agent(p, settings=Settings(hooks=hook("Stop", once)))
    r = await agent.loop.run("x")
    assert r.success and len(p.requests) == 2
    assert "tests not run" in p.requests[1][-1].content


async def test_session_start_and_pre_compact(make_agent, ws):
    mark = script(ws, "mark", "import sys,json,pathlib; d=json.load(sys.stdin); pathlib.Path(d['hook_event_name']).write_text('x')")
    block = script(ws, "nocompact", "import sys; sys.exit(2)")
    s = Settings(hooks={**hook("SessionStart", mark), **hook("PreCompact", block)})
    (ws / "big.txt").write_text("text line\n" * 800)
    p = ScriptedProvider([Turn("", [("Read", {"file_path": "big.txt"})])] * 6 + [Turn("done")])
    agent, fe = make_agent(p, settings=s)
    await agent.start()
    assert (ws / "SessionStart").exists()
    agent.loop.context.window = 6000
    await agent.loop.run("x")
    assert not fe.of("compacted") and any("PreCompact" in e.get("message", "") for e in fe.of("error"))
