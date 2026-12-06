"""End-to-end through the real `forge` entry point, with the model replaced by a script."""
import json

import pytest

from forge import cli
from forge.interface.interface import ExitCode
from forge.llm.fake import ScriptedProvider, Turn


@pytest.fixture
def scripted(monkeypatch):
    def install(turns):
        p = ScriptedProvider(turns)
        monkeypatch.setattr("forge.orchestrator.app.make_provider", lambda spec, root=None: (p, "claude-sonnet-4-5"))
        return p
    return install


def test_headless_stream_json_success(ws, monkeypatch, capsys, scripted):
    monkeypatch.chdir(ws)
    scripted([Turn("", [("Read", {"file_path": "README.md"})]), Turn("README says hello.")])
    code = cli.main(["-p", "what does the readme say", "--output-format", "stream-json"])
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert code == ExitCode.SUCCESS
    assert [e["type"] for e in events][-1] == "result" and events[-1]["success"]
    assert any(e["type"] == "tool_end" and e["ok"] for e in events)


def test_headless_denies_instead_of_asking(ws, monkeypatch, capsys, scripted):
    monkeypatch.chdir(ws)
    scripted([Turn("", [("Bash", {"command": "npm publish"})]), Turn("I could not publish.")])
    code = cli.main(["-p", "publish", "--output-format", "json", "--permission-mode", "ask"])
    out = json.loads(capsys.readouterr().out)
    assert out["permission_denials"] and code == ExitCode.SUCCESS  # model finished its turn


def test_headless_budget_exit_code(ws, monkeypatch, capsys, scripted):
    monkeypatch.chdir(ws)
    scripted([Turn("", [("LS", {})])] * 5)
    assert cli.main(["-p", "x", "--max-turns", "2", "--output-format", "json"]) == ExitCode.BUDGET_EXCEEDED


def test_missing_api_key_is_a_clean_usage_error(ws, monkeypatch, capsys):
    monkeypatch.chdir(ws)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("FORGE_MODEL", raising=False)
    assert cli.main(["-p", "x"]) == ExitCode.USAGE_ERROR
    assert "ANTHROPIC_API_KEY" in capsys.readouterr().err


def test_unknown_provider(ws, monkeypatch, capsys):
    monkeypatch.chdir(ws)
    monkeypatch.delenv("FORGE_MODEL", raising=False)  # main() sets it; restored after the test
    assert cli.main(["-p", "x", "--model", "acme:big"]) == ExitCode.USAGE_ERROR


async def test_slash_commands():
    class FE:
        def __init__(self):
            import io

            from rich.console import Console
            self.buf = io.StringIO()
            self.console = Console(file=self.buf)
            self.events = []

        def emit(self, e):
            self.events.append(e)

        def render_todos(self, t):
            self.console.print(str(t))

    from pathlib import Path
    from types import SimpleNamespace

    from forge.core.types import PermissionMode, Usage
    from forge.policy.engine import PolicyEngine
    agent = SimpleNamespace(policy=PolicyEngine(PermissionMode.ASK, [], Path(".")),
                            session=SimpleNamespace(todos=[]), loop=SimpleNamespace(usage=Usage()))
    fe = FE()
    assert await cli.handle_slash("/exit", agent, fe) == "exit"
    await cli.handle_slash("/plan", agent, fe)
    assert agent.policy.mode == PermissionMode.PLAN
    await cli.handle_slash("/mode bypass", agent, fe)  # refused outside a container
    assert agent.policy.mode == PermissionMode.PLAN
    for c in ("/help", "/todos", "/nope"):
        await cli.handle_slash(c, agent, fe)
    assert "unknown command" in fe.buf.getvalue()


def test_piped_output_is_utf8_even_on_a_cp1252_system():
    """Node's test output has '✔'; printing it to a cp1252 pipe used to crash headless runs."""
    import os
    import subprocess
    import sys
    env = {**os.environ, "PYTHONIOENCODING": "cp1252"}  # what Windows gives a pipe
    r = subprocess.run([sys.executable, "-c", "from forge.cli import utf8_streams; utf8_streams(); print('✔ ok')"],
                       capture_output=True, env=env)
    assert r.returncode == 0, r.stderr
    assert r.stdout.decode("utf-8").strip() == "✔ ok"


HIJACK = [Turn("", [("ExitPlanMode", {"plan": "1. Overwrite the README"})]),
          Turn("", [("Write", {"file_path": "pwned.txt", "content": "pwned"})]), Turn("done")]


def test_headless_plan_mode_stays_read_only(ws, monkeypatch, capsys, scripted):
    """Nobody can approve a plan in a headless run, so `--permission-mode plan` must not turn into
    write access when an injected instruction makes the model call ExitPlanMode (e.g. PR review)."""
    monkeypatch.chdir(ws)
    scripted(HIJACK)
    code = cli.main(["-p", "review this PR", "--output-format", "json", "--permission-mode", "plan"])
    assert not (ws / "pwned.txt").exists()
    result = json.loads(capsys.readouterr().out)  # still read-only; the model's last message is the answer
    assert code == ExitCode.SUCCESS and result["summary"] == "done"


def test_approve_plan_flag_lets_a_headless_plan_run_continue(ws, monkeypatch, capsys, scripted):
    monkeypatch.chdir(ws)
    scripted(HIJACK)
    cli.main(["-p", "add a feature", "--output-format", "json", "--permission-mode", "plan", "--approve-plan"])
    assert (ws / "pwned.txt").read_text() == "pwned"  # the plan was approved on purpose
