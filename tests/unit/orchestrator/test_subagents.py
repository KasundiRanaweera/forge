"""FR-06 subagents (isolated, parallel, own tools) and FR-07 parallel writers in git worktrees."""
import asyncio
import json
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from forge.core.types import Limits, PermissionMode
from forge.llm.fake import KeyedProvider, ScriptedProvider, Turn
from forge.orchestrator.subagents import load_specs, parse_agent_file, split_tools
from forge.policy.hooks import HookRunner

REPO = Path(__file__).resolve().parents[3]
REQUIRED = {"explorer", "architect", "implementer", "tester", "reviewer", "security-auditor"}


@pytest.fixture
def agents_in(request):
    def install(root):
        shutil.copytree(REPO / ".forge/agents", root / ".forge/agents", dirs_exist_ok=True)
        if (root / ".git").exists():  # keep the repo clean for worktree tests
            subprocess.run(["git", "add", "-A"], cwd=root, check=True)
            subprocess.run(["git", "commit", "-qm", "agents"], cwd=root, check=True,
                           env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                                "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t", "PATH": __import__("os").environ["PATH"]})
        return root
    return install


def keyed(scripts, main):
    """provider_for: the main agent gets `main`; subagents share a KeyedProvider."""
    sub = KeyedProvider(scripts)

    def provider_for(name, spec):
        return (main, "claude-sonnet-4-5") if name in ("main", "summariser") else (sub, "claude-sonnet-4-5")
    return provider_for, sub


# ---- loading ------------------------------------------------------------------------------
def test_repo_ships_the_six_required_subagents():
    specs = load_specs(REPO, REPO / "nohome")
    assert REQUIRED <= specs.keys()
    assert specs["implementer"].writes and not specs["reviewer"].writes


def test_parse_errors_and_tool_patterns(tmp_path):
    with pytest.raises(ValueError):
        parse_agent_file("no frontmatter")
    with pytest.raises(ValueError):
        parse_agent_file("---\nname: x\n---\nbody")
    names, rules = split_tools(["Read", "Bash(git diff:*)", "Grep"])
    assert names == ["Read", "Bash", "Grep"] and rules[0].pattern == "git diff:*"
    s = parse_agent_file("---\nname: a\ndescription: d\ntools: Read, Grep\n---\nhi")
    assert s.tools == ["Read", "Grep"] and s.model == "inherit"


def test_shipped_agents_exist_in_any_repo(tmp_path):
    """FR-06: the 6 shipped agents load even in an unseen repo with no .forge/agents."""
    specs = load_specs(tmp_path / "unseen-repo", tmp_path / "nohome")
    assert {"explorer", "architect", "implementer", "tester", "reviewer", "security-auditor"} <= set(specs)


def test_user_and_project_agents(ws, tmp_path):
    home = tmp_path / "home"
    (home / ".forge/agents").mkdir(parents=True)
    (home / ".forge/agents/mine.md").write_text("---\nname: mine\ndescription: personal\n---\nx")
    (home / ".forge/agents/reviewer.md").write_text("---\nname: reviewer\ndescription: OLD\n---\nx")
    (ws / ".forge/agents").mkdir(parents=True)
    (ws / ".forge/agents/reviewer.md").write_text("---\nname: reviewer\ndescription: NEW\n---\nx")
    specs = load_specs(ws, home)
    assert specs["mine"].description == "personal" and specs["reviewer"].description == "NEW"


# ---- isolation & parallelism --------------------------------------------------------------
async def test_subagent_has_isolated_context_and_returns_only_summary(make_agent, ws, agents_in):
    agents_in(ws)
    main = ScriptedProvider([
        Turn("", [("Task", {"subagent_type": "explorer", "prompt": "EXPLORE: find add()"})]),
        Turn("done")])
    pf, sub = keyed({"EXPLORE": [Turn("", [("Grep", {"pattern": "def add"})]),
                                 Turn("add() is defined in src/app.py:1")]}, main)
    agent, fe = make_agent(provider_for=pf)
    await agent.loop.run("where is add?")
    result = agent.loop.history[-2].tool_result
    assert result.ok and "src/app.py:1" in result.content
    assert sub.seen == ["EXPLORE: find add()"]          # subagent saw only its task
    assert not any(m.content == "where is add?" for m in main.requests[1] if m.role == "tool")
    assert [e["agent"] for e in fe.of("tool_start") if e.get("agent")] == ["explorer"]
    assert fe.of("subagent_start") and fe.of("subagent_end")[0]["success"]


async def test_subagent_stop_hook_feedback_is_sent_to_the_subagent(make_agent, ws, agents_in):
    agents_in(ws)
    main = ScriptedProvider([
        Turn("", [("Task", {"subagent_type": "explorer", "prompt": "SUBAGENT-STOP"})]),
        Turn("subagent finished"),
    ])
    sub = ScriptedProvider([Turn("initial report"), Turn("report with test evidence")])

    def provider_for(name, model_spec):
        return (main, "claude-sonnet-4-5") if name in ("main", "summariser") else (sub, model_spec)

    agent, _ = make_agent(provider_for=provider_for)
    calls = []

    hook_group = [{"hooks": [{"type": "command", "command": "subagent-check"}]}]
    hooks = HookRunner({"Stop": hook_group, "SubagentStop": hook_group}, ws)

    async def fake_exec(command, data, limit):
        calls.append(json.loads(data))
        if len(calls) == 1:
            return 2, "", "include test evidence"
        return 0, "", ""

    hooks._exec = fake_exec
    agent.env.hooks = hooks
    agent.loop.hooks = hooks
    await agent.loop.run("Ask the explorer for a report")

    tool_result = next(m.tool_result for m in agent.loop.history if m.role == "tool")
    assert tool_result.ok and "report with test evidence" in tool_result.content
    assert calls[0]["agent_name"] == "explorer" and calls[0]["last_message"] == "initial report"
    assert any("include test evidence" in m.content for m in sub.requests[1] if m.role == "user")
    assert [payload["hook_event_name"] for payload in calls] == ["SubagentStop", "SubagentStop", "Stop"]


async def test_read_only_subagent_cannot_edit(make_agent, ws, agents_in):
    agents_in(ws)
    main = ScriptedProvider([Turn("", [("Task", {"subagent_type": "reviewer", "prompt": "REVIEW it"})]), Turn("ok")])
    edit = ("Edit", {"file_path": "src/app.py", "old_string": "a + b", "new_string": "evil"})
    pf, _ = keyed({"REVIEW": [Turn("", [("Read", {"file_path": "src/app.py"}), edit]), Turn("LGTM")]}, main)
    agent, _ = make_agent(provider_for=pf)
    await agent.loop.run("review")
    assert "evil" not in (ws / "src/app.py").read_text()


async def test_subagents_run_in_parallel(make_agent, ws, agents_in):
    agents_in(ws)
    calls = [("Task", {"subagent_type": "explorer", "prompt": f"JOB{i}"}) for i in range(3)]
    main = ScriptedProvider([Turn("", calls), Turn("ok")])
    pf, _ = keyed({f"JOB{i}": [Turn(f"result {i}", delay_s=0.4)] for i in range(3)}, main)
    agent, _ = make_agent(provider_for=pf)
    t = time.monotonic()
    await agent.loop.run("fan out")
    assert time.monotonic() - t < 1.0  # 3 x 0.4 s would be 1.2 s one after another
    contents = [m.tool_result.content for m in agent.loop.history if m.role == "tool"]
    assert [c.split("\n")[1] for c in contents] == ["result 0", "result 1", "result 2"]


async def test_plan_mode_blocks_writer_subagents(make_agent, ws, agents_in):
    agents_in(ws)
    main = ScriptedProvider([Turn("", [("Task", {"subagent_type": "implementer", "prompt": "x"})]), Turn("ok")])
    pf, _ = keyed({}, main)
    agent, _ = make_agent(provider_for=pf, mode=PermissionMode.PLAN)
    await agent.loop.run("plan")
    assert agent.loop.history[-2].tool_result.error.code == "PERMISSION_DENIED"


async def test_subagent_spend_counts_toward_the_cap(make_agent, ws, agents_in):
    from forge.core.types import Usage
    agents_in(ws)
    pricey = Usage(input_tokens=60_000, output_tokens=6_000)
    main = ScriptedProvider([Turn("", [("Task", {"subagent_type": "explorer", "prompt": "SPEND"})])] * 5)
    pf, _ = keyed({"SPEND": [Turn("done", usage=pricey)]}, main)
    agent, _ = make_agent(provider_for=pf, limits=Limits(max_cost_usd=0.60))
    r = await agent.loop.run("spend")
    assert r.stop_reason == "budget" and agent.env.spent() <= 0.60 + 0.3


# ---- parallel writers in worktrees (FR-07) ------------------------------------------------
def implementer_edit(path, old, new):
    return [Turn("", [("Read", {"file_path": path})]),
            Turn("", [("Edit", {"file_path": path, "old_string": old, "new_string": new})]),
            Turn(f"changed {path}")]


async def test_parallel_writers_merge_into_workspace(make_agent, git_ws, agents_in):
    agents_in(git_ws)
    (git_ws / "uncommitted.txt").write_text("user work in progress\n")  # must be preserved
    main = ScriptedProvider([Turn("", [
        ("Task", {"subagent_type": "implementer", "prompt": "PKG-A rename add"}),
        ("Task", {"subagent_type": "implementer", "prompt": "PKG-B edit readme"})]), Turn("both done")])
    pf, _ = keyed({"PKG-A": implementer_edit("src/app.py", "def add", "def plus"),
                   "PKG-B": implementer_edit("README.md", "hello world", "hello forge")}, main)
    agent, _ = make_agent(provider_for=pf)
    await agent.loop.run("do both")
    assert "def plus" in (git_ws / "src/app.py").read_text()
    assert "hello forge" in (git_ws / "README.md").read_text()
    assert (git_ws / "uncommitted.txt").read_text() == "user work in progress\n"
    results = [m.tool_result for m in agent.loop.history if m.role == "tool"]
    assert all(r.ok and "merged cleanly" in r.content for r in results)
    # nothing left behind: worktrees and branches cleaned up, user's branch unchanged
    wt = subprocess.run(["git", "worktree", "list"], cwd=git_ws, capture_output=True, text=True).stdout
    br = subprocess.run(["git", "branch"], cwd=git_ws, capture_output=True, text=True).stdout
    assert len(wt.strip().splitlines()) == 1 and br.strip() == "* main"
    # and it is all undoable
    agent.rewind(1)
    assert "def add" in (git_ws / "src/app.py").read_text()


async def test_textual_conflict_is_resolved_automatically(make_agent, git_ws, agents_in):
    agents_in(git_ws)
    main = ScriptedProvider([Turn("", [
        ("Task", {"subagent_type": "implementer", "prompt": "PKG-A comment"}),
        ("Task", {"subagent_type": "implementer", "prompt": "PKG-B docstring"})]), Turn("ok")])
    resolved = "def add(a, b):\n    # adds\n    \"\"\"Add.\"\"\"\n    return a + b\n\n\ndef sub(a, b):\n    return a - b\n"
    pf, _ = keyed({
        "PKG-A": implementer_edit("src/app.py", "def add(a, b):\n", "def add(a, b):\n    # adds\n"),
        "PKG-B": implementer_edit("src/app.py", "def add(a, b):\n", "def add(a, b):\n    \"\"\"Add.\"\"\"\n"),
        "conflicts in": [Turn("", [("Read", {"file_path": "src/app.py"})]),  # must Read before Write
                         Turn("", [("Write", {"file_path": "src/app.py", "content": resolved})]),
                         Turn("combined both")],
    }, main)
    agent, _ = make_agent(provider_for=pf)
    await agent.loop.run("both edit the same lines")
    notes = " ".join(m.tool_result.content for m in agent.loop.history if m.role == "tool")
    assert (git_ws / "src/app.py").read_text() == resolved, notes
    assert "resolved automatically" in notes


async def test_semantic_conflict_is_escalated(make_agent, git_ws, agents_in):
    agents_in(git_ws)
    main = ScriptedProvider([Turn("", [
        ("Task", {"subagent_type": "implementer", "prompt": "PKG-A use tax 10"}),
        ("Task", {"subagent_type": "implementer", "prompt": "PKG-B use tax 20"})]), Turn("asking user")])
    pf, _ = keyed({
        "PKG-A": implementer_edit("src/app.py", "return a + b", "return (a + b) * 1.10"),
        "PKG-B": implementer_edit("src/app.py", "return a + b", "return (a + b) * 1.20"),
        "conflicts in": [Turn("SEMANTIC_CONFLICT: 10% vs 20% tax; the user must choose")],
    }, main)
    agent, fe = make_agent(provider_for=pf)
    await agent.loop.run("conflicting packages")
    results = [m.tool_result for m in agent.loop.history if m.role == "tool"]
    assert sum(r.ok for r in results) == 1
    bad = next(r for r in results if not r.ok)
    assert bad.error.code == "SEMANTIC_CONFLICT" and "user" in bad.error.hint
    assert fe.of("escalation")
    text = (git_ws / "src/app.py").read_text()
    assert ("1.10" in text) != ("1.20" in text) and "<<<<<<<" not in text  # one side applied, no markers


async def test_writers_without_git_run_in_place(make_agent, ws, agents_in):
    agents_in(ws)
    main = ScriptedProvider([Turn("", [("Task", {"subagent_type": "implementer", "prompt": "PKG-A"})]), Turn("ok")])
    pf, _ = keyed({"PKG-A": implementer_edit("src/app.py", "def add", "def plus")}, main)
    agent, _ = make_agent(provider_for=pf)
    assert agent.env.worktrees is None
    await agent.loop.run("edit")
    assert "def plus" in (ws / "src/app.py").read_text()


async def test_more_writers_than_slots_does_not_deadlock(make_agent, git_ws, agents_in):
    agents_in(git_ws)
    for i in range(4):
        (git_ws / f"f{i}.txt").write_text(f"v{i}\n")
    subprocess.run(["git", "add", "-A"], cwd=git_ws, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "f"], cwd=git_ws, check=True)
    calls = [("Task", {"subagent_type": "implementer", "prompt": f"FILE{i}"}) for i in range(4)]
    main = ScriptedProvider([Turn("", calls), Turn("ok")])
    pf, _ = keyed({f"FILE{i}": implementer_edit(f"f{i}.txt", f"v{i}", f"w{i}") for i in range(4)}, main)
    agent, _ = make_agent(provider_for=pf)
    agent.env.factory.semaphore = asyncio.Semaphore(2)
    await asyncio.wait_for(agent.loop.run("four writers, two slots"), 30)
    assert all((git_ws / f"f{i}.txt").read_text() == f"w{i}\n" for i in range(4))
