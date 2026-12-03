"""FR-02 Glob, Grep, Bash (persistent shell), WebFetch, TodoWrite."""
import asyncio
import time
from pathlib import Path

import pytest

from forge.tools import search_tools
from forge.tools.misc_tools import TodoWriteTool, WebFetchTool, host_allowed
from forge.tools.search_tools import GlobTool, GrepTool
from forge.tools.shell_tools import BashOutputTool, BashTool, KillShellTool


@pytest.fixture(params=["rg", "python"])
def grep_backend(request, monkeypatch):
    if request.param == "python":
        monkeypatch.setattr(search_tools, "rg_path", lambda: None)
    return request.param


async def test_glob(ctx, ws, grep_backend):
    r = await GlobTool().run({"pattern": "**/*.py"}, ctx, "g")
    assert r.ok and r.content.endswith("app.py")
    assert (await GlobTool().run({"pattern": "*.zzz"}, ctx, "g")).content == "No files found."


async def test_grep_modes(ctx, ws, grep_backend):
    g = GrepTool()
    assert "app.py" in (await g.run({"pattern": r"def \w+"}, ctx, "1")).content
    content = (await g.run({"pattern": "return", "output_mode": "content"}, ctx, "2")).content
    assert ":2:" in content and ":6:" in content
    assert content_count(await g.run({"pattern": "return", "output_mode": "count"}, ctx, "3")) == 2
    assert (await g.run({"pattern": "HELLO", "case_insensitive": True, "glob": "*.md"}, ctx, "4")).content.endswith("README.md")
    assert (await g.run({"pattern": "nomatch123"}, ctx, "5")).content == "No matches found."


async def test_grep_filters_agree_with_ripgrep(ctx, ws, grep_backend):
    """The Python fallback must answer like ripgrep, or cassettes recorded without rg break on CI."""
    (ws / "top.py").write_text("x = 'hello'\n")
    g = GrepTool()
    hits = (await g.run({"pattern": "hello", "glob": "**/*.py"}, ctx, "1")).content
    assert hits.endswith("top.py") and "README" not in hits  # '**/' also matches the root folder
    assert (await g.run({"pattern": "hello", "type": "py"}, ctx, "2")).content.endswith("top.py")
    assert (await g.run({"pattern": "hello", "type": "md"}, ctx, "3")).content.endswith("README.md")
    r = await g.run({"pattern": "hello", "type": "text"}, ctx, "4")  # not a ripgrep type
    assert not r.ok and r.error.code == "GREP_FAILED"
    assert (await GlobTool().run({"pattern": "**/*.py"}, ctx, "5")).content.count(".py") == 2


def content_count(r):
    return int(r.content.rsplit(":", 1)[1])


async def test_grep_bad_regex_is_structured(ctx):
    r = await GrepTool().run({"pattern": "("}, ctx, "g")
    assert not r.ok and r.error.code == "GREP_FAILED"


# ---- persistent shell ---------------------------------------------------------------------
async def test_shell_keeps_cwd_and_env(ctx, shell, ws):
    ctx.shell = shell
    b = BashTool()
    await b.run({"command": "cd src && export FOO=bar"}, ctx, "1")
    r = await b.run({"command": "(pwd -W 2>/dev/null || pwd); echo $FOO"}, ctx, "2")
    lines = r.content.splitlines()
    assert r.ok and Path(lines[0]).samefile(ws / "src") and lines[1] == "bar"


async def test_shell_nonzero_exit_and_syntax_error_dont_break_shell(ctx, shell):
    ctx.shell = shell
    b = BashTool()
    r = await b.run({"command": "echo out; exit_code_test() { return 3; }; exit_code_test"}, ctx, "1")
    assert r.error.code == "NONZERO_EXIT" and "out" in r.content
    r = await b.run({"command": "if then fi '"}, ctx, "2")
    assert not r.ok
    assert (await b.run({"command": "echo still-alive"}, ctx, "3")).content.startswith("still-alive")


async def test_shell_quoting_and_heredoc(ctx, shell):
    ctx.shell = shell
    r = await BashTool().run({"command": "cat <<'EOF'\nit's \"quoted\" $HOME\nEOF"}, ctx, "1")
    assert r.content.startswith("it's \"quoted\" $HOME")


async def test_shell_timeout_keeps_state(ctx, shell, ws):
    ctx.shell = shell
    b = BashTool()
    await b.run({"command": "cd src"}, ctx, "0")
    t = time.monotonic()
    r = await b.run({"command": "sleep 30", "timeout": 1000}, ctx, "1")
    assert r.error.code == "TIMEOUT" and time.monotonic() - t < 6
    assert Path((await b.run({"command": "pwd -W 2>/dev/null || pwd"}, ctx, "2")).content.splitlines()[0]).samefile(ws / "src")


async def test_shell_interrupt_leaves_shell_usable(shell, ws):
    """After Esc the shell keeps the state of the last COMPLETED command (on Windows the
    shell is restarted, so changes made by the interrupted command itself may be lost)."""
    await shell.run("export KEEP=1; cd src")
    task = asyncio.ensure_future(shell.run("sleep 30"))
    await asyncio.sleep(0.5)
    await shell.interrupt()
    res = await asyncio.wait_for(task, 8)
    assert res.exit_code == 130
    after = await shell.run("echo $KEEP")
    assert after.stdout.strip() == "1" and Path(after.cwd).samefile(ws / "src")


async def test_shell_restart_restores_state(shell, ws):
    await shell.run("export A=42; cd src")
    await shell._kill()  # simulate the shell dying
    r = await shell.run("echo $A")
    assert r.stdout.strip() == "42" and Path(r.cwd).samefile(ws / "src")


async def test_background_job(ctx, shell):
    ctx.shell = shell
    start = await BashTool().run({"command": "echo first; sleep 0.3; echo second",
                                  "run_in_background": True}, ctx, "1")
    job = start.meta["bash_id"]
    out = BashOutputTool()
    await asyncio.sleep(1.0)
    r = await out.run({"bash_id": job}, ctx, "2")
    assert "exited with code 0" in r.content and "second" in r.content
    assert "(no new output)" in (await out.run({"bash_id": job}, ctx, "3")).content
    assert (await out.run({"bash_id": "nope"}, ctx, "4")).error.code == "UNKNOWN_JOB"


async def test_kill_background_job(ctx, shell):
    ctx.shell = shell
    job = (await BashTool().run({"command": "sleep 30", "run_in_background": True}, ctx, "1")).meta["bash_id"]
    assert (await KillShellTool().run({"bash_id": job}, ctx, "2")).ok
    await asyncio.sleep(0.3)
    assert "exited" in (await BashOutputTool().run({"bash_id": job}, ctx, "3")).content
    assert (await KillShellTool().run({"bash_id": "nope"}, ctx, "4")).error.code == "UNKNOWN_JOB"


async def test_bash_without_shell(ctx):
    assert (await BashTool().run({"command": "ls"}, ctx, "1")).error.code == "NO_SHELL"


# ---- WebFetch / TodoWrite -----------------------------------------------------------------
def test_host_allowlist():
    allow = ["example.com"]
    assert host_allowed("https://example.com/x", allow)
    assert host_allowed("https://docs.example.com/x", allow)
    assert not host_allowed("https://example.com.evil.io/", allow)
    assert not host_allowed("https://evilexample.com/", allow)
    assert not host_allowed("file:///etc/passwd", allow)


async def test_webfetch_blocks_non_allowlisted(ctx):
    r = await WebFetchTool().run({"url": "https://attacker.io/x"}, ctx, "w")
    assert r.error.code == "EGRESS_BLOCKED"


async def test_todowrite(ctx, session):
    t = TodoWriteTool()
    r = await t.run({"todos": [{"content": "a", "status": "completed"},
                               {"content": "b", "status": "in_progress"}]}, ctx, "t")
    assert r.ok and "1/2" in r.content and session.todos[1]["content"] == "b"
    bad = await t.run({"todos": [{"content": "a", "status": "in_progress"},
                                 {"content": "b", "status": "in_progress"}]}, ctx, "t")
    assert bad.error.code == "TOO_MANY_IN_PROGRESS"
