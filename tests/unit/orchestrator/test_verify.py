"""FR-13 self-verification: detect checks, run them after changes, loop until green, quote evidence."""
import json
import sys

from forge.core.types import Limits, PermissionMode
from forge.llm.fake import ScriptedProvider, Turn
from forge.orchestrator.verify import detect_commands
from forge.policy.rules import Settings


def names(cmds):
    return {c.name: c.command for c in cmds}


def test_detect_python(ws):
    (ws / "pyproject.toml").write_text('[tool.ruff]\nline-length=100\n[tool.mypy]\nstrict=true\n')
    (ws / "uv.lock").write_text("")
    (ws / "tests").mkdir()
    d = names(detect_commands(ws))
    assert d == {"lint": "uv run ruff check .", "typecheck": "uv run mypy .", "test": "uv run pytest -q"}


def test_detect_node_go_make_and_order(ws, tmp_path):
    (ws / "package.json").write_text(json.dumps({"scripts": {
        "build": "tsc", "lint": "eslint .", "type-check": "tsc --noEmit",
        "test": 'echo "Error: no test specified" && exit 1'}}))
    (ws / "pnpm-lock.yaml").write_text("")
    cmds = detect_commands(ws)
    assert [c.name for c in cmds] == ["build", "lint", "typecheck"]  # placeholder test script skipped
    assert cmds[0].command == "pnpm run build"
    go = tmp_path / "go"
    go.mkdir()
    (go / "go.mod").write_text("module x")
    assert names(detect_commands(go))["test"] == "go test ./..."
    mk = tmp_path / "mk"
    mk.mkdir()
    (mk / "Makefile").write_text("lint:\n\techo\ntest:\n\techo\n")
    assert names(detect_commands(mk)) == {"lint": "make lint", "test": "make test"}


def test_settings_override(ws):
    raw = {"verify": {"commands": ["make check", {"name": "test", "command": "pytest"}]}}
    assert [(c.name, c.command) for c in detect_commands(ws, raw)] == [("custom", "make check"), ("test", "pytest")]


PY = sys.executable.replace("\\", "/")  # the real interpreter (plain `python` may be a Store stub on Windows)
CHECK = f"\"{PY}\" -c \"import sys; sys.exit(0 if 'plus' in open('src/app.py').read() else 1)\""
SETTINGS = Settings(raw={"verify": {"commands": [{"name": "test", "command": CHECK}]}})


def agent_with(make_agent, turns, **kw):
    agent, fe = make_agent(ScriptedProvider(turns), settings=SETTINGS, **kw)
    agent.policy.allow_for_session("Bash", {"command": CHECK})
    return agent, fe


async def test_failing_check_sends_model_back_then_passes_with_evidence(make_agent, ws):
    read = ("Read", {"file_path": "src/app.py"})
    turns = [Turn("", [read, ("Edit", {"file_path": "src/app.py", "old_string": "a - b", "new_string": "a - b  # x"})]),
             Turn("done (wrongly)"),
             Turn("", [("Edit", {"file_path": "src/app.py", "old_string": "def add", "new_string": "def plus"})]),
             Turn("fixed")]
    agent, fe = agent_with(make_agent, turns)
    r = await agent.loop.run("rename add to plus")
    assert r.success and r.stop_reason == "done"
    feedback = [m.content for m in agent.loop.history if m.role == "user"][1]
    assert "automatic verification" in feedback and "FAILED" in feedback
    assert r.evidence and "PASS: exit 0" in r.evidence[0] and "## Verification" in r.summary
    assert [e["passed"] for e in fe.of("verification")] == [False, True]


async def test_gives_up_after_max_rounds(make_agent, ws):
    edit = ("Edit", {"file_path": "src/app.py", "old_string": "a - b", "new_string": "a - b  # x"})
    turns = [Turn("", [("Read", {"file_path": "src/app.py"}), edit])] + [Turn("done")] * 10
    agent, _ = agent_with(make_agent, turns)
    agent.loop.verifier.max_rounds = 2
    r = await agent.loop.run("x")
    assert r.stop_reason == "verification_failed" and "FAIL" in r.evidence[0]


async def test_no_changes_no_verification(make_agent):
    agent, fe = agent_with(make_agent, [Turn("", [("LS", {})]), Turn("just looked")])
    await agent.loop.run("look around")
    assert not fe.of("verification")


async def test_headless_denied_check_is_reported_not_run(make_agent, ws):
    raw = {"verify": {"commands": [{"name": "test", "command": "npm test"}]}}
    turns = [Turn("", [("Write", {"file_path": "n.txt", "content": "x"})]), Turn("done")]
    agent, fe = make_agent(ScriptedProvider(turns), settings=Settings(raw=raw), headless=True,
                           mode=PermissionMode.ACCEPT_EDITS, limits=Limits())
    r = await agent.loop.run("x")
    assert r.success and "NOT PERMITTED" in r.summary
