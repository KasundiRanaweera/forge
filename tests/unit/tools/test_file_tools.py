"""FR-02 file tools and FR-03 stale-write protection."""
import json
from pathlib import Path

from forge.tools.file_tools import EditTool, LSTool, MultiEditTool, ReadTool, WriteTool


async def read(ctx, path, **kw):
    return await ReadTool().run({"file_path": str(path), **kw}, ctx, "r")


# ---- Read ---------------------------------------------------------------------------------
async def test_read_numbers_lines_and_ranges(ctx, ws):
    r = await read(ctx, ws / "src/app.py", offset=2, limit=1)
    assert r.ok and r.content.startswith("     2\t    return a + b")
    assert "use offset=3 to continue" in r.content


async def test_read_relative_path_from_root(ctx):
    assert (await read(ctx, "README.md")).content.endswith("hello world")


async def test_read_missing_gives_structured_error(ctx, ws):
    r = await read(ctx, ws / "nope.py")
    assert not r.ok and r.error.code == "NOT_FOUND" and r.error.hint


async def test_read_directory_and_binary(ctx, ws):
    assert (await read(ctx, ws / "src")).error.code == "IS_DIRECTORY"
    (ws / "b.bin").write_bytes(b"\x00\x01\x02")
    assert (await read(ctx, ws / "b.bin")).error.code == "BINARY_FILE"


async def test_read_offset_past_end(ctx, ws):
    assert (await read(ctx, ws / "README.md", offset=99)).error.code == "OFFSET_OUT_OF_RANGE"


async def test_read_image_returns_base64(ctx, ws):
    (ws / "pic.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
    r = await read(ctx, ws / "pic.png")
    assert r.ok and r.meta["image"]["media_type"] == "image/png"


async def test_read_notebook_shows_cells_and_outputs(ctx, ws):
    nb = {"cells": [{"cell_type": "code", "source": ["print(1)"], "outputs": [{"text": ["1\n"]}]}]}
    (ws / "n.ipynb").write_text(json.dumps(nb))
    r = await read(ctx, ws / "n.ipynb")
    assert "print(1)" in r.content and "[output]" in r.content


async def test_read_empty_file(ctx, ws):
    (ws / "e.txt").write_text("")
    assert (await read(ctx, ws / "e.txt")).content == "[file is empty]"


# ---- stale-write protection (FR-03) -------------------------------------------------------
async def test_edit_refuses_unread_file(ctx, ws):
    r = await EditTool().run({"file_path": "src/app.py", "old_string": "a + b", "new_string": "b + a"},
                             ctx, "e")
    assert r.error.code == "NOT_READ" and "Read" in r.error.hint
    assert "a + b" in (ws / "src/app.py").read_text()  # unchanged


async def test_edit_refuses_file_changed_on_disk(ctx, ws):
    await read(ctx, ws / "src/app.py")
    (ws / "src/app.py").write_text("# user edited this\n")
    r = await EditTool().run({"file_path": "src/app.py", "old_string": "x", "new_string": "y"}, ctx, "e")
    assert r.error.code == "STALE_FILE" and "Read the file again" in r.error.hint


async def test_write_overwrite_needs_read_but_new_file_does_not(ctx, ws):
    w = WriteTool()
    assert (await w.run({"file_path": "README.md", "content": "x"}, ctx, "w")).error.code == "NOT_READ"
    r = await w.run({"file_path": "new/dir/f.txt", "content": "hi\n"}, ctx, "w")
    assert r.ok and (ws / "new/dir/f.txt").read_text() == "hi\n"


async def test_own_write_does_not_make_file_stale(ctx, ws):
    await read(ctx, ws / "src/app.py")
    e = EditTool()
    assert (await e.run({"file_path": "src/app.py", "old_string": "a + b", "new_string": "b + a"}, ctx, "1")).ok
    assert (await e.run({"file_path": "src/app.py", "old_string": "a - b", "new_string": "b - a"}, ctx, "2")).ok


# ---- Edit ---------------------------------------------------------------------------------
async def test_edit_refuses_non_unique_match(ctx, ws):
    await read(ctx, ws / "src/app.py")
    r = await EditTool().run({"file_path": "src/app.py", "old_string": "    return", "new_string": "  ret"},
                             ctx, "e")
    assert r.error.code == "NOT_UNIQUE" and "2 places" in r.error.message


async def test_edit_replace_all(ctx, ws):
    await read(ctx, ws / "src/app.py")
    r = await EditTool().run({"file_path": "src/app.py", "old_string": "a, b", "new_string": "x, y",
                              "replace_all": True}, ctx, "e")
    assert r.ok and (ws / "src/app.py").read_text().count("x, y") == 2


async def test_edit_no_match_and_no_change(ctx, ws):
    await read(ctx, ws / "src/app.py")
    e = EditTool()
    assert (await e.run({"file_path": "src/app.py", "old_string": "zzz", "new_string": "y"}, ctx, "1")).error.code == "NO_MATCH"
    assert (await e.run({"file_path": "src/app.py", "old_string": "a", "new_string": "a"}, ctx, "2")).error.code == "NO_CHANGE"


async def test_edit_keeps_crlf_line_endings(ctx, ws):
    (ws / "w.txt").write_bytes(b"one\r\ntwo\r\n")
    await read(ctx, ws / "w.txt")
    r = await EditTool().run({"file_path": "w.txt", "old_string": "one\ntwo", "new_string": "1\n2"}, ctx, "e")
    assert r.ok and (ws / "w.txt").read_bytes() == b"1\r\n2\r\n"


async def test_edit_missing_file(ctx):
    r = await EditTool().run({"file_path": "nope.py", "old_string": "a", "new_string": "b"}, ctx, "e")
    assert r.error.code == "NOT_FOUND"


# ---- MultiEdit ----------------------------------------------------------------------------
async def test_multiedit_is_atomic(ctx, ws):
    await read(ctx, ws / "src/app.py")
    before = (ws / "src/app.py").read_text()
    r = await MultiEditTool().run({"file_path": "src/app.py", "edits": [
        {"old_string": "def add", "new_string": "def plus"},
        {"old_string": "does-not-exist", "new_string": "x"}]}, ctx, "m")
    assert r.error.code == "NO_MATCH" and "#2" in r.error.message and "No edits were applied" in r.error.message
    assert (ws / "src/app.py").read_text() == before


async def test_multiedit_applies_in_order(ctx, ws):
    await read(ctx, ws / "src/app.py")
    r = await MultiEditTool().run({"file_path": "src/app.py", "edits": [
        {"old_string": "def add", "new_string": "def plus"},
        {"old_string": "def plus", "new_string": "def total"}]}, ctx, "m")
    assert r.ok and "def total" in (ws / "src/app.py").read_text()


# ---- LS / atomic write --------------------------------------------------------------------
async def test_ls_lists_dirs_first(ctx, ws):
    r = await LSTool().run({}, ctx, "l")
    assert r.content.splitlines()[1] == "src/"
    assert (await LSTool().run({"path": "README.md"}, ctx, "l")).error.code == "NOT_A_DIRECTORY"


async def test_write_leaves_no_temp_files(ctx, ws):
    await WriteTool().run({"file_path": "a.txt", "content": "x"}, ctx, "w")
    assert not [p for p in ws.iterdir() if p.name.endswith(".forge-tmp")]


async def test_before_write_listener_called(ctx, ws):
    seen: list[Path] = []
    ctx.session.write_listeners.append(seen.append)
    await WriteTool().run({"file_path": "a.txt", "content": "x"}, ctx, "w")
    assert seen == [(ws / "a.txt").resolve()]
