"""The 5 chaos scenarios named in the brief (section 10):

    network cut · provider outage · kill -9 mid-edit · disk full · merge conflict between subagents

Each one checks the same promise: FORGE fails safely (clear stop reason / exit code, no
half-written files, a session that can be resumed) and loses no work.
"""
import errno
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from forge.interface.headless import exit_code_for
from forge.interface.interface import ExitCode
from forge.llm.fake import KeyedProvider, ScriptedProvider, Turn
from forge.llm.interface import ProviderError
from forge.policy.rules import Settings

REPO = Path(__file__).resolve().parents[2]
EDIT = ("Edit", {"file_path": "src/app.py", "old_string": "a + b", "new_string": "a + b + 1"})


class Down(ScriptedProvider):
    """A provider whose network is cut: every call fails with a connection error."""
    def __init__(self, name="down", status=None):
        super().__init__([])
        self.name, self.status, self.calls = name, status, 0

    async def stream(self, *a, **k):
        self.calls += 1
        raise ProviderError("connection reset by peer" if self.status is None else f"HTTP {self.status}",
                            self.status, True)
        yield  # pragma: no cover


def chain(*providers):
    """provider_for that routes the main spec + one fallback to the given providers."""
    by_spec = {"anthropic:main": providers[0], "openai:backup": providers[1]}
    return lambda name, spec: (by_spec.get(spec, providers[0]), spec.partition(":")[2])


SETTINGS = Settings(models={"orchestrator": "anthropic:main", "fallback": ["openai:backup"]})


@pytest.fixture(autouse=True)
def no_backoff_wait(monkeypatch):
    monkeypatch.setattr("forge.llm.router.backoff_delay", lambda *a, **k: 0.0)


# ---- 1. network cut -----------------------------------------------------------------------
async def test_network_cut(make_agent, ws, monkeypatch):
    """Both providers unreachable: retries, failover, then a clean stop (exit 5). Nothing is
    half done, and when the network comes back the same session simply continues."""
    monkeypatch.setenv("FORGE_MODEL", "anthropic:main")
    a, b = Down("anthropic"), Down("openai")
    agent, fe = make_agent(provider_for=chain(a, b), settings=SETTINGS)
    before = (ws / "src/app.py").read_text()
    r = await agent.loop.run("edit the app")
    assert r.stop_reason == "provider_error" and exit_code_for(r, False) == ExitCode.PROVIDER_ERROR
    assert a.calls == 4 and b.calls == 4                      # retried, then failed over, then gave up
    assert [e["type"] for e in fe.events if e["type"] in ("retry", "failover")].count("failover") == 1
    assert (ws / "src/app.py").read_text() == before
    # network back: the next run on the same, consistent history works
    good = ScriptedProvider([Turn("", [("Read", {"file_path": "src/app.py"}), EDIT]), Turn("done")])
    agent.loop.provider.chain = [(good, "main")]
    assert (await agent.loop.run("try again")).success and "a + b + 1" in (ws / "src/app.py").read_text()


async def test_network_cut_during_webfetch(ctx, monkeypatch):
    import httpx

    from forge.tools.misc_tools import WebFetchTool

    def cut(req):
        raise httpx.ConnectError("network is unreachable")
    real = httpx.AsyncClient
    monkeypatch.setattr("forge.tools.misc_tools.httpx.AsyncClient",
                        lambda *a, **k: real(*a, transport=httpx.MockTransport(cut), **k))
    r = await WebFetchTool().run({"url": "https://example.com/docs"}, ctx, "w")
    assert r.error.code == "FETCH_FAILED" and r.error.hint


# ---- 2. provider outage -------------------------------------------------------------------
async def test_provider_outage(make_agent, ws, monkeypatch):
    """Primary returns 529 Overloaded: FORGE retries with backoff, fails over to the second
    provider and finishes the task; cost is charged at the backup's price."""
    monkeypatch.setenv("FORGE_MODEL", "anthropic:main")
    outage = Down("anthropic", status=529)
    backup = ScriptedProvider([Turn("", [("Read", {"file_path": "src/app.py"}), EDIT]), Turn("done")])
    agent, fe = make_agent(provider_for=chain(outage, backup), settings=SETTINGS)
    r = await agent.loop.run("edit the app")
    assert r.success and "a + b + 1" in (ws / "src/app.py").read_text()
    assert outage.calls == 4 and fe.of("failover")   # 2nd turn skips the dead provider (circuit breaker)
    assert set(agent.loop.cost_by_model) == {"backup"}


# ---- 3. kill -9 mid-edit ------------------------------------------------------------------
MID_EDIT_KILLER = textwrap.dedent('''
    import asyncio, os, signal, sys
    from pathlib import Path
    import forge.tools.fsutil as fsutil
    from forge.core.types import Limits, PermissionMode
    from forge.llm.fake import ScriptedProvider, Turn
    from forge.orchestrator.app import build_agent
    from forge.policy.rules import Settings
    from tests.conftest import RecordingFrontend

    real_replace = os.replace
    def die_mid_edit(src, dst):
        # the new content is fully written to a temp file, the checkpoint is logged,
        # and we die right before the rename that would make it visible
        if str(dst).endswith("app.py"):
            os.kill(os.getpid(), signal.SIGKILL if hasattr(signal, "SIGKILL") else signal.SIGTERM)
        return real_replace(src, dst)
    fsutil.os.replace = die_mid_edit

    root = Path(sys.argv[1])
    p = ScriptedProvider([
        Turn("", [("Write", {"file_path": "first.txt", "content": "finished before the crash"})]),
        Turn("", [("Read", {"file_path": "src/app.py"}),
                  ("Edit", {"file_path": "src/app.py", "old_string": "a + b", "new_string": "a + b + 1"})]),
        Turn("never reached")])
    agent = build_agent(root, RecordingFrontend(), PermissionMode.ACCEPT_EDITS, Limits(), provider=p,
                        model="claude-sonnet-4-5", settings=Settings(), build_index=False)
    asyncio.run(agent.loop.run("two edits"))
''')


async def test_kill_9_mid_edit(ws, make_agent, tmp_path):
    """Killed at the worst moment of a file edit. Each file is either fully old or fully new,
    the earlier edit is kept, the half-done edit is reported, and the session resumes."""
    script = tmp_path / "killer.py"
    script.write_text(MID_EDIT_KILLER)
    original = (ws / "src/app.py").read_text()
    r = subprocess.run([sys.executable, str(script), str(ws)], cwd=REPO,
                       env={**os.environ, "PYTHONPATH": str(REPO)}, capture_output=True, timeout=60)
    assert r.returncode != 0  # it really died
    assert (ws / "src/app.py").read_text() == original          # never half-written
    assert (ws / "first.txt").read_text() == "finished before the crash"
    resumed, _ = make_agent(ScriptedProvider([Turn("resumed")]), resume="latest")
    assert any("not started" in n for n in resumed.resume_notes)  # the pending edit is accounted for
    assert {f["path"] for f in resumed.recorder.files} == {"first.txt"}
    assert resumed.loop.history[-1].tool_result.error.code == "INTERRUPTED"
    assert (await resumed.loop.run("continue")).success
    # A kill -9 between "temp file written" and "rename" can leave one hidden *.forge-tmp file;
    # it is never mistaken for the real file and is safe to delete.
    assert all(p.name.startswith(".app.py.") for p in (ws / "src").iterdir() if p.name.endswith(".forge-tmp"))


# ---- 4. disk full -------------------------------------------------------------------------
def enospc(*a, **k):
    raise OSError(errno.ENOSPC, "No space left on device")


async def test_disk_full_while_writing_a_file(make_agent, ws, monkeypatch):
    """The file write fails: the original file is untouched, no temp file is left behind,
    the model gets a structured DISK_FULL error and is told not to retry."""
    agent, _ = make_agent(ScriptedProvider([Turn("", [("Read", {"file_path": "src/app.py"}), EDIT]),
                                            Turn("The disk is full; please free space.")]))
    original = (ws / "src/app.py").read_text()
    import forge.tools.fsutil as fsutil
    real_fdopen = fsutil.os.fdopen

    def fdopen_full(fd, mode="r", *a, **k):
        f = real_fdopen(fd, mode, *a, **k)
        f.write = enospc
        return f
    monkeypatch.setattr(fsutil.os, "fdopen", fdopen_full)
    r = await agent.loop.run("edit")
    err = agent.loop.history[-2].tool_result.error
    assert err.code == "DISK_FULL" and "do not retry" in err.hint and r.success
    assert (ws / "src/app.py").read_text() == original
    assert not [p for p in (ws / "src").iterdir() if p.name.endswith(".forge-tmp")]


async def test_disk_full_for_the_session_log(make_agent, ws, monkeypatch):
    """The session log can't be written: FORGE stops instead of making changes it could not
    recover; once space is back, the session resumes from the last good record."""
    agent, fe = make_agent(ScriptedProvider([Turn("", [("Write", {"file_path": "x.txt", "content": "x"})]),
                                             Turn("done")]))
    sid = agent.recorder.session_id
    monkeypatch.setattr("forge.state.session_store.os.write", enospc)
    r = await agent.loop.run("write a file")
    assert r.stop_reason == "disk_full" and not (ws / "x.txt").exists()
    assert any("session log" in e["message"] for e in fe.of("error"))
    monkeypatch.undo()                                          # space freed
    resumed, _ = make_agent(ScriptedProvider([Turn("ok")]), resume=sid)
    assert (await resumed.loop.run("continue")).success


# ---- 5. merge conflict between subagents --------------------------------------------------
def implementer(path, old, new):
    return [Turn("", [("Read", {"file_path": path})]),
            Turn("", [("Edit", {"file_path": path, "old_string": old, "new_string": new})]),
            Turn(f"changed {path}")]


@pytest.mark.parametrize("resolvable", [True, False], ids=["textual", "semantic"])
async def test_merge_conflict_between_subagents(make_agent, git_ws, resolvable):
    """Two parallel implementers change the same line. A textual conflict is resolved
    automatically; a semantic one is escalated. Either way the workspace never contains
    conflict markers and no worktrees are left behind."""
    shutil.copytree(REPO / ".forge/agents", git_ws / ".forge/agents")
    subprocess.run(["git", "add", "-A"], cwd=git_ws, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "a"], cwd=git_ws, check=True)
    main = ScriptedProvider([Turn("", [
        ("Task", {"subagent_type": "implementer", "prompt": "PKG-A"}),
        ("Task", {"subagent_type": "implementer", "prompt": "PKG-B"})]), Turn("reported to user")])
    combined = "def add(a, b):\n    return (a + b) * 2 + 1\n\n\ndef sub(a, b):\n    return a - b\n"
    scripts = {"PKG-A": implementer("src/app.py", "return a + b", "return (a + b) * 2"),
               "PKG-B": implementer("src/app.py", "return a + b", "return a + b + 1"),
               "conflicts in": ([Turn("", [("Read", {"file_path": "src/app.py"})]),
                                 Turn("", [("Write", {"file_path": "src/app.py", "content": combined})]),
                                 Turn("kept both")] if resolvable else
                                [Turn("SEMANTIC_CONFLICT: doubling vs +1 changes the meaning; ask the user")])}
    sub = KeyedProvider(scripts)
    agent, fe = make_agent(provider_for=lambda n, s: ((main if n in ("main", "summariser") else sub), "m"),
                           root=git_ws)
    await agent.loop.run("two packages")
    text = (git_ws / "src/app.py").read_text()
    assert "<<<<<<<" not in text and ">>>>>>>" not in text
    if resolvable:
        assert text == combined
    else:
        assert fe.of("escalation") and ("* 2" in text) != ("+ 1" in text)
    wt = subprocess.run(["git", "worktree", "list"], cwd=git_ws, capture_output=True, text=True).stdout
    assert len(wt.strip().splitlines()) == 1
