"""FR-16 (custom slash commands, lazy skills) and FR-17 (OTel spans, replayable transcript,
live dashboard)."""
import asyncio
import json
import shutil
from pathlib import Path

import httpx

from forge import cli
from forge.context.extensions import (
    SkillTool,
    expand_slash,
    load_commands,
    load_skills,
    skills_prompt,
    split_frontmatter,
)
from forge.interface.dashboard import DashboardFrontend, DashboardHub
from forge.interface.replay import to_markdown, transcript_events
from forge.llm.fake import KeyedProvider, ScriptedProvider, Turn
from forge.state.telemetry import read_spans

REPO = Path(__file__).resolve().parents[3]


# ---- FR-16: slash commands ----------------------------------------------------------------
def write_cmd(folder: Path, name: str, text: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.md").write_text(text)


def test_commands_load_and_expand(ws, tmp_path):
    home = tmp_path / "home"
    write_cmd(home / ".forge/commands", "review", "---\ndescription: OLD\n---\nold body")
    write_cmd(home / ".forge/commands", "mine", "Personal: $ARGUMENTS")
    write_cmd(ws / ".forge/commands", "review", "---\ndescription: Review a file\nargument-hint: <path>\n---\n"
                                                "Review $ARGUMENTS. Start with $1, then $2.")
    write_cmd(ws / ".forge/commands", "plain", "Run the linters.")
    write_cmd(ws / ".forge/commands", "bad name!", "x")
    cmds = load_commands(ws, home)
    assert set(cmds) == {"review", "mine", "plain"} and cmds["review"].description == "Review a file"
    assert expand_slash('/review a.py "b c.py"', cmds) == 'Review a.py "b c.py". Start with a.py, then b c.py.'
    assert expand_slash("/review", cmds) == "Review . Start with , then ."
    assert expand_slash("/plain fast please", cmds) == "Run the linters.\n\nfast please"
    assert expand_slash("/mine hi", cmds) == "Personal: hi"
    assert expand_slash("/unknown x", cmds) is None and expand_slash("not a command", cmds) is None
    assert split_frontmatter("---\n: [bad yaml\n---\nbody") == ({}, "body")


def test_headless_expands_custom_command(ws, monkeypatch, capsys):
    write_cmd(ws / ".forge/commands", "greet", "Say hello to $ARGUMENTS")
    p = ScriptedProvider([Turn("hello!")])
    monkeypatch.chdir(ws)
    monkeypatch.setattr("forge.orchestrator.app.make_provider", lambda spec, root=None: (p, "claude-sonnet-4-5"))
    assert cli.main(["-p", "/greet Kasundi", "--output-format", "json"]) == 0
    assert p.requests[0][0].content == "Say hello to Kasundi"


def test_repl_runs_custom_command_and_lists_it_in_help(ws, monkeypatch):
    from tests.unit.interface.test_tui_and_interactive import run_repl
    write_cmd(ws / ".forge/commands", "greet", "---\ndescription: Say hello\n---\nSay hello to $ARGUMENTS")
    code, out, p = run_repl(ws, monkeypatch, ["/help", "/greet team", "/exit"], [Turn("hi team")])
    assert "/greet" in out and "Say hello" in out and "running /greet" in out
    assert p.requests[0][-1].content == "Say hello to team"


# ---- FR-16: lazily loaded skills ----------------------------------------------------------
SKILL = "---\nname: release-notes\ndescription: Write release notes from git history\n---\nSECRET_BODY: use the team template in template.md\n"


def make_skill(ws):
    d = ws / ".forge/skills/release-notes"
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(SKILL)
    (d / "template.md").write_text("## Changes\n")
    bad = ws / ".forge/skills/nodesc"
    bad.mkdir(parents=True)
    (bad / "SKILL.md").write_text("---\nname: nodesc\n---\nbody")


async def test_only_frontmatter_is_in_context_until_invoked(make_agent, ws):
    make_skill(ws)
    skills = load_skills(ws, ws / "nohome")
    assert set(skills) == {"release-notes"} and skills["release-notes"].files == ["template.md"]
    assert "SECRET_BODY" not in skills_prompt(skills) and "release-notes: Write release notes" in skills_prompt(skills)
    p = ScriptedProvider([Turn("", [("Skill", {"name": "release-notes"})]), Turn("done")])
    agent, _ = make_agent(p)
    assert "release-notes" in agent.loop.system_prompt() and "SECRET_BODY" not in agent.loop.system_prompt()
    await agent.loop.run("write release notes")
    loaded = agent.loop.history[-2].tool_result
    assert loaded.ok and "SECRET_BODY" in loaded.content and "template.md" in loaded.content
    assert "SECRET_BODY" not in agent.loop.system_prompt()  # prompt (and its cache) unchanged


async def test_skill_tool_errors_and_protection(ctx, ws):
    make_skill(ws)
    tool = SkillTool(load_skills(ws, ws / "nohome"))
    assert (await tool.run({"name": "nope"}, ctx, "1")).error.code == "UNKNOWN_SKILL"
    from forge.core.types import Decision, PermissionMode
    from forge.policy.engine import PolicyEngine
    pe = PolicyEngine(PermissionMode.ACCEPT_EDITS, [], ws)
    assert pe.check("Write", {"file_path": ".forge/skills/x/SKILL.md"}).decision == Decision.DENY
    assert pe.check("Skill", {"name": "release-notes"}).decision == Decision.ALLOW


# ---- FR-17: OpenTelemetry spans -----------------------------------------------------------
async def test_one_span_per_run_turn_tool_and_subagent(make_agent, ws):
    import forge.orchestrator.flow  # noqa: F401  importing the CrewAI flow must not disable FORGE's tracing

    shutil.copytree(REPO / ".forge/agents", ws / ".forge/agents")
    main = ScriptedProvider([Turn("", [("Read", {"file_path": "README.md"}),
                                       ("Task", {"subagent_type": "explorer", "prompt": "EXPLORE"})]),
                             Turn("done")])
    sub = KeyedProvider({"EXPLORE": [Turn("", [("LS", {})]), Turn("found it")]})
    agent, _ = make_agent(provider_for=lambda n, s: ((main if n in ("main", "summariser") else sub), "claude-sonnet-4-5"))
    await agent.loop.run("look around")
    spans = read_spans(ws / ".forge/traces" / f"{agent.recorder.session_id}.jsonl")
    by_name = {}
    for s in spans:
        by_name.setdefault(s["name"], []).append(s)
    assert len(by_name["forge.run"]) == 2          # main run + the subagent's run
    assert len(by_name["forge.turn"]) == 4         # 2 main turns + 2 subagent turns
    assert len(by_name["forge.subagent"]) == 1
    tools = {s["attributes"]["forge.tool"]: s for s in by_name["forge.tool"]}
    assert set(tools) == {"Read", "Task", "LS"}
    ids = {s["span_id"]: s for s in spans}
    chain, node = [], tools["LS"]                  # LS (in the subagent) -> ... -> main run
    while node:
        chain.append(node["name"])
        node = ids.get(node["parent_id"])
    assert chain == ["forge.tool", "forge.turn", "forge.run", "forge.subagent", "forge.tool",
                     "forge.turn", "forge.run"]
    turn = by_name["forge.turn"][0]["attributes"]
    assert turn["forge.input_tokens"] == 100 and turn["forge.cost_usd"] > 0
    assert len({s["trace_id"] for s in spans}) == 1  # one trace for the whole request


# ---- FR-17: replayable transcript ---------------------------------------------------------
async def test_transcript_replays_as_events_and_markdown(make_agent, ws, monkeypatch, capsys):
    p = ScriptedProvider([Turn("Reading.", [("Read", {"file_path": "README.md"}), ("Read", {"file_path": "nope"})]),
                          Turn("", [("Write", {"file_path": "n.txt", "content": "x"})]), Turn("All done.")])
    agent, _ = make_agent(p)
    await agent.loop.run("look and write")
    agent.rewind(1)
    sid = agent.recorder.session_id
    ev = transcript_events(ws, sid)
    kinds = [e["type"] for e in ev]
    assert kinds[0] == "replay_meta" and "user" in kinds and kinds.count("tool_start") == 3
    assert {"file", "rewind"} <= set(kinds)
    md = to_markdown(ev)
    assert "## You\n\nlook and write" in md and "`Read(README.md)`" in md and "NOT_FOUND" in md
    assert "changed `n.txt`" in md and "rewound to before turn 1" in md
    monkeypatch.chdir(ws)
    assert cli.main(["--replay", sid, "--output-format", "text"]) == 0
    assert "## You" in capsys.readouterr().out
    assert cli.main(["--replay", "no-such-session"]) == 2


# ---- FR-17: live dashboard ----------------------------------------------------------------
async def test_dashboard_serves_page_state_and_live_events():
    hub = DashboardHub("s-1", budget_usd=0.6)
    port = await hub.start(0)
    base = f"http://127.0.0.1:{port}"
    try:
        async with httpx.AsyncClient(timeout=5) as c:
            page = await c.get(base + "/")
            assert page.status_code == 200 and "FORGE" in page.text and "EventSource" in page.text
            assert (await c.get(base + "/missing")).status_code == 404

            received = []

            async def listen():
                async with c.stream("GET", base + "/events") as r:
                    async for line in r.aiter_lines():
                        if line.startswith("data: "):
                            received.append(json.loads(line[6:]))
                            return
            task = asyncio.ensure_future(listen())
            await asyncio.sleep(0.2)
            fe = DashboardFrontend(type("Inner", (), {"emit": lambda self, e: None, "x": 1})(), hub)
            for e in [{"type": "mode", "mode": "plan"},
                      {"type": "subagent_start", "id": "t1", "agent": "explorer", "description": "map"},
                      {"type": "tool_start", "id": "a", "name": "Grep", "summary": "Grep(x)", "args": {}, "agent": "explorer"},
                      {"type": "tool_end", "id": "a", "name": "Grep", "ok": False, "error": "NOT_FOUND", "preview": ""},
                      {"type": "subagent_end", "id": "t1", "agent": "explorer", "success": True, "cost_usd": 0.02},
                      {"type": "usage", "turn": 2, "cost_usd": 0.05, "input_tokens": 1000, "output_tokens": 50,
                       "cache_hit_rate": 0.7},
                      {"type": "todos", "todos": [{"content": "a", "status": "pending"}]},
                      {"type": "text", "text": "hi"}, {"type": "done", "stop_reason": "done", "success": True}]:
                fe.emit(e)
            await asyncio.wait_for(task, 5)
            assert received[0]["type"] == "mode" and fe.x == 1
            st = (await c.get(base + "/state")).json()
    finally:
        await hub.close()
    assert st["session"] == "s-1" and st["mode"] == "plan" and st["totals"]["cost_usd"] == 0.07
    assert st["totals"]["tool_calls"] == 1 and st["totals"]["errors"] == 1
    assert st["totals"]["cache_hit_rate"] == 0.7 and st["todos"][0]["content"] == "a"
    sub = st["agents"]["t1"]
    assert sub["name"] == "explorer" and sub["status"] == "done" and sub["tools"] == 1
    assert st["agents"]["main"]["status"] == "done"
    assert not any(entry["type"] == "text" for entry in st["log"])


def test_cli_dashboard_flag(ws, monkeypatch, capsys):
    p = ScriptedProvider([Turn("ok")])
    monkeypatch.chdir(ws)
    monkeypatch.setattr("forge.orchestrator.app.make_provider", lambda spec, root=None: (p, "claude-sonnet-4-5"))
    assert cli.main(["-p", "hi", "--dashboard", "0", "--output-format", "json"]) == 0
    assert "dashboard on http://127.0.0.1:" in capsys.readouterr().err
