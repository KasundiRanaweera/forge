"""The CrewAI Flow pipeline: explore -> plan -> approve -> implement -> verify (fix loop) -> review."""
import shutil
from pathlib import Path

from forge.llm.fake import KeyedProvider, ScriptedProvider, Turn
from forge.orchestrator.flow import run_workflow
from tests.conftest import RecordingFrontend

REPO = Path(__file__).resolve().parents[3]
PLAN = "Plan.\n\nWork packages:\n1. Rename add to plus in src/app.py\n2. Update README greeting\n"


def scripts(tester_turns):
    return {
        "Map the code": [Turn("src/app.py:1 defines add; tests: pytest")],
        "Write the plan": [Turn(PLAN)],
        "this one): Rename add": [Turn("", [("Read", {"file_path": "src/app.py"})]),
                       Turn("", [("Edit", {"file_path": "src/app.py", "old_string": "def add", "new_string": "def plus"})]),
                       Turn("renamed")],
        "this one): Update README": [Turn("", [("Read", {"file_path": "README.md"})]),
                            Turn("", [("Edit", {"file_path": "README.md", "old_string": "hello world", "new_string": "hello forge"})]),
                            Turn("updated")],
        "Run the project's tests": tester_turns,
        "The tests fail": [Turn("fixed the import")],
        "Review the uncommitted": [Turn("LGTM")],
        "Audit the uncommitted": [Turn("no issues")],
    }


def provider_for(sub):
    main = ScriptedProvider([])
    return lambda name, spec: ((main if name in ("main", "summariser") else sub), "claude-sonnet-4-5")


async def test_workflow_happy_path_with_one_fix_round(make_agent, git_ws):
    shutil.copytree(REPO / ".forge/agents", git_ws / ".forge/agents")
    tester = [Turn("2 failed\nVERDICT: FAIL"), Turn("all passed\nVERDICT: PASS")]

    class Shared(KeyedProvider):  # each tester run is a new conversation: 1st FAIL, 2nd PASS
        def _turns_for(self, messages):
            if "Run the project's tests" in messages[0].content:
                return [tester.pop(0)] if tester else [Turn("VERDICT: PASS")]
            return super()._turns_for(messages)
    sub = Shared(scripts([]))
    agent, fe = make_agent(provider_for=provider_for(sub), root=git_ws)
    r = await run_workflow(agent, "rename add to plus and greet forge")
    assert r.success and r.stop_reason == "success"
    assert "def plus" in (git_ws / "src/app.py").read_text()
    assert "hello forge" in (git_ws / "README.md").read_text()
    steps = [e["step"] for e in fe.of("workflow")]
    assert steps == ["explore", "plan", "implement", "verify", "fix", "verify", "review"]
    assert [t["status"] for t in agent.session.todos] == ["completed", "completed"]
    assert "LGTM" in r.summary and "no issues" in r.summary


async def test_workflow_plan_rejected(make_agent, git_ws):
    shutil.copytree(REPO / ".forge/agents", git_ws / ".forge/agents")
    sub = KeyedProvider(scripts([]))
    agent, fe = make_agent(provider_for=provider_for(sub), root=git_ws,
                           frontend=RecordingFrontend(plan_reply=("reject", "")))
    r = await run_workflow(agent, "x")
    assert r.stop_reason == "plan_rejected" and "def add" in (git_ws / "src/app.py").read_text()


async def test_workflow_gives_up_after_max_attempts(make_agent, git_ws):
    shutil.copytree(REPO / ".forge/agents", git_ws / ".forge/agents")

    class AlwaysFail(KeyedProvider):
        def _turns_for(self, messages):
            if "Run the project's tests" in messages[0].content:
                return [Turn("VERDICT: FAIL")]
            return super()._turns_for(messages)
    agent, fe = make_agent(provider_for=provider_for(AlwaysFail(scripts([]))), root=git_ws)
    r = await run_workflow(agent, "x", max_fix_attempts=2)
    assert r.stop_reason == "verification_failed" and not r.success
    assert [e["step"] for e in fe.of("workflow")].count("fix") == 2
