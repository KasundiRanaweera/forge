"""FR-10: snapshots of every file change, /rewind of files + conversation, crash-safe resume."""
import json
import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from forge.core.types import Message
from forge.llm.fake import ScriptedProvider, Turn
from forge.state.checkpoints import ABSENT, sha
from forge.state.recorder import Recorder
from forge.state.session_store import SessionStore

EDIT_ADD = ("Edit", {"file_path": "src/app.py", "old_string": "a + b", "new_string": "a + b + 0"})


# ---- session log --------------------------------------------------------------------------
def test_log_survives_torn_last_line(ws):
    store = SessionStore(ws)
    store.log_message(Message("user", "hello"))
    with open(store.path, "ab") as f:
        f.write(b'{"type": "message", "m": {"role": "assi')  # kill -9 mid-write
    loaded = store.load()
    assert [m.content for m in loaded.history] == ["hello"] and loaded.torn_lines == 1


def test_latest_session(ws):
    a = SessionStore(ws, "a")
    a.log_message(Message("user", "x"))
    time.sleep(0.01)
    b = SessionStore(ws, "b")
    b.log_message(Message("user", "y"))
    assert SessionStore.latest(ws) == "b" and SessionStore.list_sessions(ws) == ["a", "b"]


# ---- recorder: file tools -----------------------------------------------------------------
def test_every_write_is_snapshotted(ws):
    rec = Recorder(ws)
    rec.new_turn(0)
    p = ws / "new.txt"
    tok = rec.before_write(p, b"v1")
    p.write_bytes(b"v1")
    rec.after_write(tok)
    records = [json.loads(line) for line in rec.store.path.read_text().splitlines()]
    pending, done = records[0], records[1]
    assert pending["type"] == "file_pending" and pending["before"] == ABSENT
    assert done["type"] == "file" and done["after"] == sha(b"v1")
    assert rec.checkpoints.get_blob(done["after"]) == b"v1"


async def test_rewind_restores_files_and_conversation(make_agent, ws):
    p = ScriptedProvider([
        Turn("", [("Read", {"file_path": "src/app.py"}), ("Write", {"file_path": "notes.txt", "content": "n"})]),
        Turn("turn 1 done"),
        Turn("", [("Read", {"file_path": "src/app.py"}), EDIT_ADD]),
        Turn("turn 2 done"),
    ])
    agent, _ = make_agent(p)
    original = (ws / "src/app.py").read_text()
    await agent.loop.run("first")
    await agent.loop.run("second")
    assert "a + b + 0" in (ws / "src/app.py").read_text()

    restored = agent.rewind(2)
    assert restored == ["src/app.py"] and (ws / "src/app.py").read_text() == original
    assert (ws / "notes.txt").exists()                      # turn 1 change kept
    assert agent.loop.history[-1].content == "turn 1 done"  # conversation cut too
    restored = agent.rewind(1)
    assert not (ws / "notes.txt").exists() and agent.loop.history == []
    with pytest.raises(ValueError):
        agent.rewind(5)


async def test_rewind_forces_reread(make_agent, ws):
    p = ScriptedProvider([Turn("", [("Read", {"file_path": "src/app.py"}), EDIT_ADD]), Turn("ok"),
                          Turn("", [EDIT_ADD]), Turn("ok")])
    agent, _ = make_agent(p)
    await agent.loop.run("one")
    agent.rewind(1)
    await agent.loop.run("again")
    assert agent.loop.history[-2].tool_result.error.code == "NOT_READ"


async def test_bash_changes_are_captured_and_rewound(make_agent, git_ws):
    p = ScriptedProvider([Turn("", [("Bash", {"command": "sed -i.bak s/return/RETURN/ src/app.py && rm src/app.py.bak && echo gen > gen.txt"})]),
                          Turn("ok")])
    agent, _ = make_agent(p, root=git_ws)
    agent.policy.allow_for_session("Bash", {"command": "sed -i.bak s/return/RETURN/ src/app.py && rm src/app.py.bak && echo gen > gen.txt"})
    original = (git_ws / "src/app.py").read_text()
    await agent.loop.run("change via bash")
    assert "RETURN" in (git_ws / "src/app.py").read_text() and (git_ws / "gen.txt").exists()
    assert sorted(f["path"] for f in agent.recorder.files) == ["gen.txt", "src/app.py"]
    agent.rewind(1)
    assert (git_ws / "src/app.py").read_text() == original and not (git_ws / "gen.txt").exists()
    # the user's own git index was never touched
    out = subprocess.run(["git", "status", "--porcelain"], cwd=git_ws, capture_output=True, text=True).stdout
    assert out.strip() == ""


async def test_bash_rewind_keeps_crlf_line_endings(make_agent, git_ws):
    """Windows: git stores LF but the file on disk has CRLF (core.autocrlf=true).
    Rewind must restore the on-disk bytes, not git's internal form."""
    subprocess.run(["git", "config", "core.autocrlf", "true"], cwd=git_ws, check=True)
    (git_ws / "crlf.txt").write_bytes(b"one\r\ntwo\r\n")
    subprocess.run(["git", "add", "-A"], cwd=git_ws, check=True)
    subprocess.run(["git", "commit", "-qm", "crlf"], cwd=git_ws, check=True)
    cmd = "printf 'changed\\n' > crlf.txt"
    agent, _ = make_agent(ScriptedProvider([Turn("", [("Bash", {"command": cmd})]), Turn("ok")]), root=git_ws)
    agent.policy.allow_for_session("Bash", {"command": cmd})
    await agent.loop.run("change it")
    assert (git_ws / "crlf.txt").read_bytes() == b"changed\n"
    agent.rewind(1)
    assert (git_ws / "crlf.txt").read_bytes() == b"one\r\ntwo\r\n"
    out = subprocess.run(["git", "status", "--porcelain"], cwd=git_ws, capture_output=True, text=True).stdout
    assert out.strip() == ""


# ---- crash recovery -----------------------------------------------------------------------
def test_recover_pending_writes(ws):
    rec = Recorder(ws, "crash")
    rec.new_turn(0)
    done, notdone = ws / "done.txt", ws / "notdone.txt"
    rec.before_write(done, b"new")   # crash after the write, before the commit record
    done.write_bytes(b"new")
    rec.before_write(notdone, b"x")  # crash before the write
    loaded, notes = Recorder(ws, "crash").load()
    assert any("completed" in n for n in notes) and any("not started" in n for n in notes)
    again = Recorder(ws, "crash").store.load()
    assert [f["path"] for f in again.files] == ["done.txt"]


async def test_resume_restores_history_todos_and_repairs_tool_calls(make_agent, ws):
    p = ScriptedProvider([Turn("", [("TodoWrite", {"todos": [{"content": "a", "status": "in_progress"}]}),
                                    ("Read", {"file_path": "README.md"})]), Turn("done")])
    agent, _ = make_agent(p)
    await agent.loop.run("goal")
    # Simulate a crash between the model's tool call and the tool result:
    from forge.core.types import ToolCall
    agent.recorder.log_message(Message("assistant", "", [ToolCall("lost1", "Read", {"file_path": "x"})]))
    sid = agent.recorder.session_id

    resumed, _ = make_agent(ScriptedProvider([Turn("continuing")]), resume=sid)
    h = resumed.loop.history
    assert h[0].content == "goal" and h[-1].tool_result.error.code == "INTERRUPTED"
    assert resumed.session.todos == [{"content": "a", "status": "in_progress"}]
    assert any("marked INTERRUPTED" in n for n in resumed.resume_notes)
    assert (await resumed.loop.run("go on")).success
    resumed2, _ = make_agent(ScriptedProvider([]), resume="latest")
    assert resumed2.recorder.session_id == sid


CRASHER = textwrap.dedent('''
    import asyncio, sys
    from pathlib import Path
    from forge.core.types import Limits, PermissionMode
    from forge.llm.fake import ScriptedProvider, Turn
    from forge.orchestrator.app import build_agent
    from forge.policy.rules import Settings
    from tests.conftest import RecordingFrontend
    root = Path(sys.argv[1])
    p = ScriptedProvider([
        Turn("", [("Read", {"file_path": "src/app.py"}),
                  ("Edit", {"file_path": "src/app.py", "old_string": "a + b", "new_string": "a + b + 1"})]),
        Turn("", [("Write", {"file_path": "second.txt", "content": "two"})]),
        Turn("", [("Bash", {"command": "echo ready > ready.flag; sleep 60"})]),
        Turn("never reached")])
    agent = build_agent(root, RecordingFrontend(), PermissionMode.ACCEPT_EDITS,
                        Limits(), provider=p, model="claude-sonnet-4-5", settings=Settings(), build_index=False)
    agent.policy.allow_for_session("Bash", {"command": "echo ready > ready.flag; sleep 60"})
    asyncio.run(agent.loop.run("make two edits then wait"))
''')


@pytest.mark.skipif(sys.platform == "win32", reason="uses POSIX kill -9; Windows uses TerminateProcess in CI")
async def test_kill_minus_9_then_resume_loses_no_edits(ws, make_agent, tmp_path):
    script = tmp_path / "crasher.py"
    script.write_text(CRASHER)
    repo = Path(__file__).parents[3]
    proc = subprocess.Popen([sys.executable, str(script), str(ws)], cwd=repo,
                            env={**os.environ, "PYTHONPATH": str(repo)},
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        for _ in range(200):  # wait until it is inside the long Bash command
            if (ws / "ready.flag").exists():
                break
            time.sleep(0.05)
        assert (ws / "ready.flag").exists(), proc.stderr.read1().decode() if proc.poll() is not None else "timeout"
        os.kill(proc.pid, signal.SIGKILL)  # kill -9
        proc.wait(5)
    finally:
        if proc.poll() is None:
            proc.kill()
    resumed, _ = make_agent(ScriptedProvider([Turn("resumed fine")]), resume="latest")
    assert "a + b + 1" in (ws / "src/app.py").read_text() and (ws / "second.txt").read_text() == "two"
    assert {f["path"] for f in resumed.recorder.files} >= {"src/app.py", "second.txt"}
    assert resumed.loop.history[-1].tool_result.error.code == "INTERRUPTED"  # the killed Bash call
    assert (await resumed.loop.run("continue")).success
    assert resumed.rewind(1) and (ws / "src/app.py").read_text().count("a + b + 1") == 0
