"""Interactive mode: TUI rendering, permission / plan prompts, Esc watcher, REPL + slash commands,
MCP server in-process, WebFetch happy paths."""
import contextlib
import io
import os
import sys
import time

import pytest
from rich.console import Console

from forge import cli
from forge.interface.keys import EscWatcher
from forge.interface.tui import TuiFrontend
from forge.llm.fake import ScriptedProvider, Turn


def tui():
    buf = io.StringIO()
    return TuiFrontend(Console(file=buf, width=120, force_terminal=False)), buf


EVENTS = [
    {"type": "text", "text": "Hello "}, {"type": "text", "text": "world"},
    {"type": "tool_start", "id": "1", "name": "Read", "summary": "Read(a.py)", "args": {}},
    {"type": "tool_end", "id": "1", "name": "Read", "ok": True, "error": None, "preview": ""},
    {"type": "tool_start", "id": "2", "name": "Bash", "summary": "Bash([rm] -rf)", "args": {}, "agent": "tester"},
    {"type": "tool_end", "id": "2", "name": "Bash", "ok": False, "error": "PERMISSION_DENIED", "preview": "no [way]", "agent": "tester"},
    {"type": "todos", "todos": [{"content": "a", "status": "completed"}, {"content": "b", "status": "in_progress"},
                                {"content": "c", "status": "pending"}]},
    {"type": "mode", "mode": "accept-edits"}, {"type": "usage"}, {"type": "context"},
    {"type": "error", "message": "boom"},
    {"type": "subagent_start", "agent": "explorer", "description": "map code"},
    {"type": "subagent_end", "agent": "explorer", "success": True, "cost_usd": 0.01},
    {"type": "subagent_end", "agent": "tester", "success": False, "cost_usd": 0.0},
    {"type": "escalation", "message": "SEMANTIC_CONFLICT in a.py"},
    {"type": "compacted", "messages_before": 50, "messages_after": 9},
    {"type": "verification", "passed": False, "markdown": "**test: FAIL**"},
    {"type": "retry", "provider": "anthropic", "attempt": 1, "delay_s": 1.5},
    {"type": "failover", "from": "anthropic:a", "to": "openai:b"},
    {"type": "redacted", "count": 2}, {"type": "hook", "event": "Stop", "command": "lint", "exit_code": 2},
    {"type": "hook", "event": "Stop", "command": "lint", "exit_code": 0},
    {"type": "mcp", "server": "github", "tools": 12}, {"type": "workflow", "step": "plan"},
    {"type": "done", "success": True, "stop_reason": "done", "turns": 3, "cost_usd": 0.0123},
    {"type": "done", "success": False, "stop_reason": "budget", "turns": 9, "cost_usd": 0.6},
]


def test_every_event_renders():
    fe, buf = tui()
    for e in EVENTS:
        fe.emit(e)
    out = buf.getvalue()
    for needle in ("Hello world", "● Read(a.py)", "✓", "tester:", "PERMISSION_DENIED", "To-do", "☑ a",
                   "▶ b", "mode → accept-edits", "error: boom", "subagent explorer", "Merge conflict needs you",
                   "context compacted: 50 → 9", "Verification", "retry 1", "switching model", "2 secret(s)",
                   "hook Stop", "MCP server github: 12", "── plan ──", "$0.0123", "budget"):
        assert needle in out, needle
    assert "[rm]" in out  # Rich markup in tool text is escaped, not interpreted


async def test_permission_prompt_answers(monkeypatch):
    fe, _ = tui()
    answers = iter(["maybe", "a", "y", "", "n"])
    monkeypatch.setattr(fe.console, "input", lambda prompt: next(answers))
    assert await fe.ask_permission("Bash", "needs approval", {"command": "npm test"}) == "always"
    assert await fe.ask_permission("Edit", "r", {"file_path": "a.py"}) == "yes"
    assert await fe.ask_permission("Edit", "r", {}) == "no"
    assert await fe.ask_permission("Edit", "r", {}) == "no"


async def test_plan_review_prompt(monkeypatch):
    fe, _ = tui()
    answers = iter(["?", "a", "r", "do it differently", "r", ""])
    monkeypatch.setattr(fe.console, "input", lambda prompt: next(answers))
    assert await fe.review_plan("1. step") == ("approve", "1. step")
    assert await fe.review_plan("1. step") == ("reject", "do it differently")
    assert await fe.review_plan("1. step") == ("reject", "")

    async def edited(plan):
        return "1. edited"
    monkeypatch.setattr(fe, "_edit", edited)
    monkeypatch.setattr(fe.console, "input", lambda prompt: "e")
    assert await fe.review_plan("1. step") == ("edit", "1. edited")


async def test_prompts_show_the_letters_to_type(monkeypatch):
    """Rich reads "[y]" as a style tag and drops it, so the prompt showed "es / lways ... / o:"."""
    fe, buf = tui()
    answers = iter(["y", "a"])
    monkeypatch.setattr("builtins.input", lambda *a: next(answers))
    await fe.ask_permission("Bash", "r", {})
    await fe.review_plan("1. step")
    out = buf.getvalue()
    assert "Allow? [y]es / [a]lways this session / [n]o:" in out
    assert "[a]pprove / [e]dit / [r]eject:" in out


async def test_prompts_pause_the_esc_watcher(monkeypatch):
    fe, _ = tui()
    fe.watcher = EscWatcher(lambda: None)
    seen = []
    monkeypatch.setattr(fe.console, "input", lambda p: seen.append(fe.watcher._pause.is_set()) or "y")
    await fe.ask_permission("Bash", "r", {})
    assert seen == [True] and not fe.watcher._pause.is_set()


def test_esc_watcher_does_nothing_without_a_terminal(monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO())
    w = EscWatcher(lambda: None)
    w.start()
    assert w._thread is None
    w.stop()


@pytest.mark.skipif(sys.platform == "win32", reason="uses a POSIX pseudo-terminal")
def test_esc_watcher_detects_bare_esc_but_not_arrow_keys(monkeypatch):
    import pty
    master, slave = pty.openpty()
    stdin = os.fdopen(slave, "r")
    monkeypatch.setattr(sys, "stdin", stdin)
    hits = []
    w = EscWatcher(lambda: hits.append(time.time()))
    w.start()
    try:
        time.sleep(0.2)
        os.write(master, b"\x1b[A")      # arrow up: an escape SEQUENCE, must be ignored
        time.sleep(0.3)
        assert hits == []
        os.write(master, b"x")            # ordinary key: ignored
        os.write(master, b"\x1b")         # bare Esc: interrupt
        for _ in range(40):
            if hits:
                break
            time.sleep(0.05)
        assert len(hits) == 1
        with w.paused():
            os.write(master, b"\x1b\n")  # input typed while paused belongs to the prompt
            assert stdin.readline() == "\x1b\n"
            time.sleep(0.2)
        assert len(hits) == 1
    finally:
        w.stop()
        stdin.close()
        os.close(master)


# ---- the interactive REPL -----------------------------------------------------------------
class FakePrompt:
    def __init__(self, lines):
        self.lines = list(lines)

    async def prompt_async(self, *a, **k):
        if not self.lines:
            raise EOFError
        line = self.lines.pop(0)
        if line is KeyboardInterrupt:
            raise KeyboardInterrupt
        return line


def run_repl(ws, monkeypatch, lines, turns, argv=()):
    p = ScriptedProvider(turns)
    monkeypatch.chdir(ws)
    monkeypatch.setattr("forge.orchestrator.app.make_provider", lambda spec, root=None: (p, "claude-sonnet-4-5"))
    monkeypatch.setattr("prompt_toolkit.PromptSession", lambda *a, **k: FakePrompt(lines))
    # patch_stdout needs a real console on Windows (fails under IDE terminals / CI): not under test here
    monkeypatch.setattr("prompt_toolkit.patch_stdout.patch_stdout", lambda *a, **k: contextlib.nullcontext())
    buf = io.StringIO()
    # very wide: long Windows CI temp paths must not wrap the text the test looks for
    monkeypatch.setattr("forge.interface.tui.Console", lambda **k: Console(file=buf, width=10_000))
    code = cli.main(list(argv))
    return code, buf.getvalue(), p


def test_repl_session_with_slash_commands(ws, monkeypatch):
    lines = ["", "/help", "/agents", "/index", "/context", "/cost", "/todos", "/verify",
             "/remember --local prefers tabs", "/remember", "/mode accept-edits", "/mode nonsense",
             "change the readme", "/rewind", "/rewind 9", "/rewind 1", "/context compact", "/commit",
             "/exit"]
    turns = [Turn("", [("Read", {"file_path": "README.md"}),
                       ("Edit", {"file_path": "README.md", "old_string": "hello world", "new_string": "hi"})]),
             Turn("Changed the greeting.")]
    code, out, p = run_repl(ws, monkeypatch, lines, turns)
    assert code == 0
    for needle in ("Commands:", "security-auditor", "files", "tokens", "cache read", "(empty)",
                   "no verification commands", "FORGE.local.md", "nothing to remember", "mode → accept-edits",
                   "Changed the greeting.", "1: change the readme", "no turn 9", "restored 1 file",
                   "compacted to", "not a git repository"):
        assert needle in out, needle
    assert (ws / "README.md").read_text() == "# demo\nhello world\n"  # /rewind 1 undid the edit
    assert "prefers tabs" in (ws / "FORGE.local.md").read_text()


def test_repl_goal_argument_plan_mode_and_ctrl_c(ws, monkeypatch):
    turns = [Turn("", [("ExitPlanMode", {"plan": "1. look"})]), Turn("ok")]
    monkeypatch.setattr("forge.interface.tui.TuiFrontend.review_plan",
                        lambda self, plan: _const(("approve", plan)))
    code, out, p = run_repl(ws, monkeypatch, [KeyboardInterrupt], turns,
                            argv=["inspect things", "--permission-mode", "plan"])
    assert code == 0 and "mode → accept-edits" in out and "▶ look" in out


async def _const(v):
    return v


def test_repl_resume_message(ws, monkeypatch):
    run_repl(ws, monkeypatch, ["say hi", "/exit"], [Turn("hi!")])
    code, out, _ = run_repl(ws, monkeypatch, ["/exit"], [], argv=["--resume"])
    assert "resumed 2 messages" in out


def test_main_handles_ctrl_c_and_provider_errors(monkeypatch):
    def boom(*a, **k):
        raise KeyboardInterrupt
    monkeypatch.setattr(cli, "run_interactive", boom)
    assert cli.main([]) == 130


# ---- MCP server, in-process -----------------------------------------------------------------
async def test_mcp_server_in_process(make_agent, ws):
    from mcp.shared.memory import create_connected_server_and_client_session

    from forge.core.types import PermissionMode
    from forge.interface.mcp_server import build_server
    agent, _ = make_agent(ScriptedProvider([]), mode=PermissionMode.PLAN, headless=True)
    server = build_server(agent)
    async with create_connected_server_and_client_session(server) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        assert "Read" in names and "TodoWrite" not in names
        r = await client.call_tool("Read", {"file_path": "README.md"})
        assert not r.isError and "hello world" in r.content[0].text
        r = await client.call_tool("Write", {"file_path": "x.txt", "content": "x"})
        assert r.isError and "PERMISSION_DENIED" in r.content[0].text
        r = await client.call_tool("Task", {})
        assert r.isError


# ---- WebFetch happy paths -----------------------------------------------------------------
async def test_webfetch_html_redirect_and_errors(ctx, monkeypatch):
    import httpx

    from forge.tools.misc_tools import WebFetchTool
    pages = {
        "https://example.com/a": httpx.Response(302, headers={"location": "/b"}),
        "https://example.com/b": httpx.Response(200, text="<html><head><title>t</title><script>evil()</script>"
                                                "</head><body><h1>Docs</h1><p>Use it.</p></body></html>",
                                                headers={"content-type": "text/html"}),
        "https://example.com/json": httpx.Response(200, text='{"k": 1}', headers={"content-type": "application/json"}),
        "https://example.com/404": httpx.Response(404),
        "https://example.com/loop": httpx.Response(302, headers={"location": "/loop"}),
    }
    real = httpx.AsyncClient
    monkeypatch.setattr("forge.tools.misc_tools.httpx.AsyncClient",
                        lambda *a, **k: real(*a, transport=httpx.MockTransport(lambda r: pages[str(r.url)]), **k))
    w = WebFetchTool()
    r = await w.run({"url": "https://example.com/a"}, ctx, "1")
    assert r.ok and "Docs\nUse it." in r.content and "evil" not in r.content
    assert r.content.startswith('<untrusted_web_content url="https://example.com/b">')
    assert '{"k": 1}' in (await w.run({"url": "https://example.com/json", "max_chars": 500}, ctx, "2")).content
    assert (await w.run({"url": "https://example.com/404"}, ctx, "3")).error.code == "HTTP_ERROR"
    assert (await w.run({"url": "https://example.com/loop"}, ctx, "4")).error.code == "TOO_MANY_REDIRECTS"
