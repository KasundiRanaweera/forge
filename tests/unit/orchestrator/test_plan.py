"""FR-05 plan mode: read-only exploration -> written plan -> approve / edit / reject -> live to-dos."""
from forge.core.types import PermissionMode
from forge.llm.fake import ScriptedProvider, Turn
from forge.orchestrator.plan import plan_to_todos
from tests.conftest import RecordingFrontend

PLAN = """## Goal
Rename add to plus.

## Steps
1. Rename `add` in src/app.py
2. Update callers
3. Run the tests
"""


def test_plan_to_todos_uses_last_numbered_list():
    text = "Context:\n1. not a step\n\nSteps:\n1. **First**\n2) Second\n"
    assert [t["content"] for t in plan_to_todos(text)] == ["First", "Second"]
    assert plan_to_todos("- [ ] a\n- [x] b")[1]["content"] == "b"
    assert plan_to_todos("no list")[0]["content"] == "Carry out the approved plan"


def test_plan_to_todos_keeps_snake_case_names():
    """Underscores inside names are not Markdown emphasis: test_store.py must not become teststore.py."""
    text = "1. Edit tests/test_store.py: add test_restock\n2. Run `__init__.py` checks, _quickly_\n"
    assert [t["content"] for t in plan_to_todos(text)] == [
        "Edit tests/test_store.py: add test_restock", "Run __init__.py checks, quickly"]


async def test_no_change_before_approval_then_todos(make_agent, ws):
    fe = RecordingFrontend(plan_reply=("approve", ""))
    edit = ("Edit", {"file_path": "src/app.py", "old_string": "def add", "new_string": "def plus"})
    p = ScriptedProvider([
        Turn("", [("Read", {"file_path": "src/app.py"}), edit]),   # edit tried during planning
        Turn("", [("ExitPlanMode", {"plan": PLAN})]),
        Turn("", [edit]),
        Turn("done"),
    ])
    agent, _ = make_agent(p, mode=PermissionMode.PLAN, frontend=fe)
    assert "Plan mode is ON" in agent.loop.system_prompt()
    r = await agent.loop.run("rename add")
    tools = [m.tool_result for m in agent.loop.history if m.role == "tool"]
    assert tools[1].error.code == "PERMISSION_DENIED"            # blocked before approval
    assert fe.plans == [PLAN] and agent.policy.mode == PermissionMode.ACCEPT_EDITS
    assert [t["content"] for t in agent.session.todos] == ["Rename add in src/app.py",
                                                          "Update callers", "Run the tests"]
    assert agent.session.todos[0]["status"] == "in_progress"
    assert fe.of("todos") and fe.of("mode")[-1]["mode"] == "accept-edits"
    assert tools[3].ok and "def plus" in (ws / "src/app.py").read_text() and r.success


async def test_edited_plan_is_used(make_agent):
    fe = RecordingFrontend(plan_reply=("edit", "Steps:\n1. Only this\n"))
    p = ScriptedProvider([Turn("", [("ExitPlanMode", {"plan": PLAN})]), Turn("ok")])
    agent, _ = make_agent(p, mode=PermissionMode.PLAN, frontend=fe)
    await agent.loop.run("x")
    assert [t["content"] for t in agent.session.todos] == ["Only this"]
    assert "Only this" in agent.loop.history[-2].tool_result.content


async def test_reject_with_feedback_stays_in_plan_mode(make_agent):
    fe = RecordingFrontend(plan_reply=("reject", "also update the docs"))
    p = ScriptedProvider([Turn("", [("ExitPlanMode", {"plan": PLAN})]), Turn("revising")])
    agent, _ = make_agent(p, mode=PermissionMode.PLAN, frontend=fe)
    await agent.loop.run("x")
    err = agent.loop.history[-2].tool_result.error
    assert err.code == "PLAN_REJECTED" and "docs" in err.message
    assert agent.policy.mode == PermissionMode.PLAN


async def test_reject_without_feedback_stops(make_agent):
    fe = RecordingFrontend(plan_reply=("reject", ""))
    p = ScriptedProvider([Turn("", [("ExitPlanMode", {"plan": PLAN})]), Turn("should not run")])
    agent, _ = make_agent(p, mode=PermissionMode.PLAN, frontend=fe)
    r = await agent.loop.run("x")
    assert r.stop_reason == "plan_rejected" and len(p.requests) == 1


async def test_exit_plan_mode_outside_plan_mode(make_agent):
    p = ScriptedProvider([Turn("", [("ExitPlanMode", {"plan": "x"})]), Turn("ok")])
    agent, _ = make_agent(p, mode=PermissionMode.ACCEPT_EDITS)
    await agent.loop.run("x")
    assert agent.loop.history[-2].tool_result.error.code == "NOT_IN_PLAN_MODE"
