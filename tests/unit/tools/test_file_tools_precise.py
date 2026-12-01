"""Write / Edit / MultiEdit / LS / notebook rendering: exact results, checkpoint calls and CRLF handling."""
import json

from forge.tools.file_tools import (
    EDIT_HINTS,
    EditTool,
    LSTool,
    MultiEditTool,
    WriteTool,
    _render_notebook,
    apply_edit,
)
from forge.tools.interface import ToolContext
from forge.tools.read_tracker import ReadTracker


class FakeSession:
    """Records the checkpoint protocol: before_write (with the new bytes) then after_write."""

    def __init__(self):
        self.read_tracker = ReadTracker()
        self.calls = []

    def before_write(self, path, data):
        self.calls.append(("before", path, data))
        return "tok"

    def after_write(self, path, token):
        self.calls.append(("after", path, token))


def setup(tmp_path, name="f.txt", data=b"one\ntwo\nthree\n", read=True):
    s = FakeSession()
    ctx = ToolContext(tmp_path, s)
    p = tmp_path / name
    if data is not None:
        p.write_bytes(data)
        if read:
            s.read_tracker.record(p, data)
    return ctx, s, p


async def test_write_create_and_update(tmp_path):
    ctx, s, p = setup(tmp_path, "new.txt", data=None)
    r = await WriteTool().run({"file_path": "new.txt", "content": "a\nb"}, ctx, "w1")
    assert (r.call_id, r.ok, r.content) == ("w1", True, f"Created {p} (2 lines).")
    assert r.meta == {"changed_paths": [str(p)]}
    assert s.calls == [("before", p, b"a\nb"), ("after", p, "tok")] and p.read_bytes() == b"a\nb"
    assert s.read_tracker.check_write(p) is None                       # recorded as read
    r = await WriteTool().run({"file_path": "new.txt", "content": "x"}, ctx, "w2")
    assert r.content == f"Updated {p} (1 lines)."


async def test_write_refusals(tmp_path):
    ctx, s, p = setup(tmp_path, read=False)
    r = await WriteTool().run({"file_path": str(p), "content": "x"}, ctx, "w")
    assert (r.call_id, r.ok, r.error.code) == ("w", False, "NOT_READ") and s.calls == []
    (tmp_path / "d").mkdir()
    r = await WriteTool().run({"file_path": "d", "content": "x"}, ctx, "w")
    assert (r.call_id, r.error.code, r.error.message, r.error.hint) == \
        ("w", "IS_DIRECTORY", f"{tmp_path / 'd'} is a directory.", "Give a file path.")


def test_apply_edit():
    assert apply_edit("a b a", "a", "a", False) == (None, "NO_CHANGE", "old_string and new_string are identical.")
    assert apply_edit("a", "", "x", False) == (None, "EMPTY_MATCH", "old_string is empty.")
    assert apply_edit("a", "z", "x", False) == (None, "NO_MATCH", "old_string was not found in the file.")
    assert apply_edit("a b a", "a", "x", False) == (None, "NOT_UNIQUE", "old_string matches 2 places.")
    assert apply_edit("a b a", "a", "x", True) == ("x b x", "", "")
    assert apply_edit("a b", "a", "x", False) == ("x b", "", "")
    assert apply_edit("a b", "a", "x", True) == ("x b", "", "")


async def test_edit_success_and_snippet(tmp_path):
    ctx, s, p = setup(tmp_path)
    r = await EditTool().run({"file_path": "f.txt", "old_string": "two", "new_string": "TWO"}, ctx, "e")
    assert r.ok and r.content.startswith(f"Edited {p}.\n") and "TWO" in r.content
    assert r.meta == {"changed_paths": [str(p)]} and p.read_bytes() == b"one\nTWO\nthree\n"
    assert s.calls == [("before", p, b"one\nTWO\nthree\n"), ("after", p, "tok")]


async def test_edit_errors(tmp_path):
    ctx, s, p = setup(tmp_path)
    r = await EditTool().run({"file_path": "f.txt", "old_string": "zz", "new_string": "y"}, ctx, "e")
    assert (r.error.code, r.error.message, r.error.hint) == \
        ("NO_MATCH", f"{p}: old_string was not found in the file.", EDIT_HINTS["NO_MATCH"])
    r = await EditTool().run({"file_path": "nope.txt", "old_string": "a", "new_string": "b"}, ctx, "e")
    assert (r.error.code, r.error.message, r.error.hint) == \
        ("NOT_FOUND", f"{tmp_path / 'nope.txt'} does not exist.", "Use Write to create a new file.")
    assert s.calls == []


async def test_edit_and_multiedit_keep_crlf(tmp_path):
    for tool, args in [(EditTool(), {"old_string": "one\ntwo", "new_string": "1\n2"}),
                       (EditTool(), {"old_string": "one\r\ntwo", "new_string": "1\r\n2"}),
                       (MultiEditTool(), {"edits": [{"old_string": "one\ntwo", "new_string": "1\n2"}]}),
                       (MultiEditTool(), {"edits": [{"old_string": "one\r\ntwo", "new_string": "1\r\n2"}]})]:
        ctx, _, p = setup(tmp_path, data=b"one\r\ntwo\r\nthree\r\n")
        r = await tool.run({"file_path": "f.txt", **args}, ctx, "x")
        assert r.ok, r.error
        assert p.read_bytes() == b"1\r\n2\r\nthree\r\n"


async def test_multiedit_applies_in_order(tmp_path):
    ctx, s, p = setup(tmp_path, data=b"a a b\n")
    edits = [{"old_string": "a", "new_string": "c", "replace_all": True}, {"old_string": "c c", "new_string": "d"}]
    r = await MultiEditTool().run({"file_path": "f.txt", "edits": edits}, ctx, "m")
    assert (r.call_id, r.ok, r.content) == ("m", True, f"Applied 2 edits to {p}.")
    assert r.meta == {"changed_paths": [str(p)]} and p.read_bytes() == b"d b\n"
    assert s.calls == [("before", p, b"d b\n"), ("after", p, "tok")]
    assert s.read_tracker.check_write(p) is None


async def test_multiedit_is_all_or_nothing(tmp_path):
    ctx, s, p = setup(tmp_path, data=b"a a b\n")
    edits = [{"old_string": "b", "new_string": "B"}, {"old_string": "a", "new_string": "x"}]
    r = await MultiEditTool().run({"file_path": "f.txt", "edits": edits}, ctx, "m")
    assert (r.call_id, r.ok, r.error.code) == ("m", False, "NOT_UNIQUE")
    assert r.error.message == f"{p}: edit #2 failed: old_string matches 2 places. No edits were applied."
    assert r.error.hint == EDIT_HINTS["NOT_UNIQUE"] + " Fix that edit and resend the whole list."
    assert p.read_bytes() == b"a a b\n" and s.calls == []
    r = await MultiEditTool().run({"file_path": "missing", "edits": edits}, ctx, "m")
    assert r.error.code == "NOT_FOUND"


async def test_ls(tmp_path):
    ctx, _, _ = setup(tmp_path, data=None)
    (tmp_path / "b.txt").write_text("")
    (tmp_path / "A.txt").write_text("")
    (tmp_path / "zdir").mkdir()
    (tmp_path / ".hidden").write_text("")
    r = await LSTool().run({}, ctx, "l")
    assert (r.call_id, r.content) == ("l", f"{tmp_path}\nzdir/\n.hidden\nA.txt\nb.txt")
    r = await LSTool().run({"path": "b.txt"}, ctx, "l")
    assert (r.error.code, r.error.message, r.error.hint) == \
        ("NOT_A_DIRECTORY", f"{tmp_path / 'b.txt'} is not a directory.", "Use Read for files, or Glob to search.")


async def test_ls_limit(tmp_path, monkeypatch):
    ctx, _, _ = setup(tmp_path, data=None)
    monkeypatch.setattr(LSTool, "MAX", 2)
    for n in "abcd":
        (tmp_path / n).write_text("")
    r = await LSTool().run({}, ctx, "l")
    assert r.content == f"{tmp_path}\na\nb\n[2 more entries not shown]"
    monkeypatch.setattr(LSTool, "MAX", 4)
    assert "more entries" not in (await LSTool().run({}, ctx, "l")).content


def test_render_notebook():
    nb = {"cells": [
        {"cell_type": "markdown", "source": ["# Title\n", "text"]},
        {"cell_type": "code", "source": ["print(1)"], "outputs": [
            {"text": ["1\n", "2"]},
            {"data": {"text/plain": "3"}},
            {"data": {"image/png": "..."}},
            {"data": {}},
            {"text": "", "data": {"text/plain": ["4", "5"]}},
        ]},
        {"cell_type": "code"},
    ]}
    assert _render_notebook(json.dumps(nb).encode()) == (
        "# --- cell 0 [markdown] ---\n# Title\ntext\n\n"
        "# --- cell 1 [code] ---\nprint(1)\n\n# [output]\n1\n2\n\n# [output]\n3\n\n"
        "# [output: image/png]\n\n# [output]\n45\n\n"
        "# --- cell 2 [code] ---\n")
    assert _render_notebook(b"{}") == ""
