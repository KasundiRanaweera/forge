"""Read, Write, Edit, MultiEdit, LS (FR-02) - all guarded by the ReadTracker (FR-03)."""
from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

from forge.core.types import ToolResult
from forge.tools.fsutil import atomic_write, detect_newline, resolve
from forge.tools.interface import Tool, ToolContext

IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
               ".gif": "image/gif", ".webp": "image/webp"}
MAX_LINE_CHARS = 2000
DEFAULT_LIMIT = 2000
MAX_IMAGE_BYTES = 5 * 1024 * 1024


def _number(lines: list[str], start: int) -> str:
    out = []
    for i, line in enumerate(lines, start=start):
        if len(line) > MAX_LINE_CHARS:
            line = line[:MAX_LINE_CHARS] + " …[line truncated]"
        out.append(f"{i:>6}\t{line}")
    return "\n".join(out)


def _render_notebook(raw: bytes) -> str:
    nb = json.loads(raw)
    parts = []
    for i, cell in enumerate(nb.get("cells", [])):
        src = "".join(cell.get("source", []))
        parts.append(f"# --- cell {i} [{cell.get('cell_type')}] ---\n{src}")
        for out in cell.get("outputs", []):
            text = out.get("text") or out.get("data", {}).get("text/plain") or ""
            if isinstance(text, list):
                text = "".join(text)
            if text:
                parts.append(f"# [output]\n{text}")
            elif "image/png" in out.get("data", {}):
                parts.append("# [output: image/png]")
    return "\n\n".join(parts)


class ReadTool(Tool):
    name = "Read"
    description = (
        "Read a file from the workspace. Returns lines numbered like `cat -n`. Use offset/limit "
        "for large files. Also reads images (png/jpg/gif/webp) and Jupyter notebooks. You must "
        "Read a file before you Edit or overwrite it."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "file_path": {"type": "string", "description": "Absolute or workspace-relative path"},
            "offset": {"type": "integer", "minimum": 1, "description": "1-based first line"},
            "limit": {"type": "integer", "minimum": 1, "description": "Number of lines"},
        },
        "required": ["file_path"],
        "additionalProperties": False,
    }
    read_only = True
    concurrency_safe = True

    async def run(self, args: dict[str, Any], ctx: ToolContext, call_id: str) -> ToolResult:
        path = resolve(ctx.root, args["file_path"])
        if not path.exists():
            return self.fail(call_id, "NOT_FOUND", f"{path} does not exist.",
                             "Check the path, or use Glob to find the file.")
        if path.is_dir():
            return self.fail(call_id, "IS_DIRECTORY", f"{path} is a directory.",
                             "Use LS or Glob to list a directory.")
        raw = path.read_bytes()
        ctx.session.read_tracker.record(path, raw)

        suffix = path.suffix.lower()
        if suffix in IMAGE_TYPES:
            if len(raw) > MAX_IMAGE_BYTES:
                return self.fail(call_id, "TOO_LARGE", f"Image is {len(raw)} bytes.",
                                 "Images over 5 MB cannot be sent to the model.")
            return self.ok(call_id, f"[image {path.name}, {len(raw)} bytes]",
                           image={"media_type": IMAGE_TYPES[suffix],
                                  "data": base64.b64encode(raw).decode()})
        if suffix == ".ipynb":
            try:
                return self.ok(call_id, _render_notebook(raw))
            except (json.JSONDecodeError, AttributeError):
                pass  # fall through and show it as text
        if b"\x00" in raw[:8192]:
            return self.fail(call_id, "BINARY_FILE", f"{path} looks like a binary file.",
                             "Binary files cannot be read as text.")

        text = raw.decode("utf-8", errors="replace")
        if not text:
            return self.ok(call_id, "[file is empty]")
        lines = text.splitlines()
        offset = args.get("offset", 1)
        limit = args.get("limit", DEFAULT_LIMIT)
        chunk = lines[offset - 1: offset - 1 + limit]
        if not chunk:
            return self.fail(call_id, "OFFSET_OUT_OF_RANGE",
                             f"offset {offset} is past the end ({len(lines)} lines).",
                             f"Use an offset between 1 and {len(lines)}.")
        body = _number(chunk, offset)
        end = offset - 1 + len(chunk)
        if end < len(lines):
            body += f"\n[showing lines {offset}-{end} of {len(lines)}; use offset={end + 1} to continue]"
        memory = getattr(ctx.session, "memory", None)
        notes = memory.notes_for(path) if memory else ""   # subfolder FORGE.md, first time only
        if notes:
            body += f"\n\n{notes}"
        return self.ok(call_id, body)


class WriteTool(Tool):
    name = "Write"
    description = (
        "Create a new file or completely replace an existing one. To change part of an existing "
        "file, prefer Edit. Overwriting an existing file requires reading it first."
    )
    input_schema = {
        "type": "object",
        "properties": {"file_path": {"type": "string"}, "content": {"type": "string"}},
        "required": ["file_path", "content"],
        "additionalProperties": False,
    }

    async def run(self, args: dict[str, Any], ctx: ToolContext, call_id: str) -> ToolResult:
        path = resolve(ctx.root, args["file_path"])
        if path.is_dir():
            return self.fail(call_id, "IS_DIRECTORY", f"{path} is a directory.", "Give a file path.")
        err = ctx.session.read_tracker.check_write(path)
        if err:
            return ToolResult(call_id=call_id, ok=False, error=err)
        existed = path.exists()
        data = args["content"].encode("utf-8")
        token = ctx.session.before_write(path, data)   # checkpoint first (FR-10)
        atomic_write(path, data)
        ctx.session.after_write(path, token)           # confirm checkpoint, update code index
        ctx.session.read_tracker.record(path, data)
        verb = "Updated" if existed else "Created"
        return self.ok(call_id, f"{verb} {path} ({args['content'].count(chr(10)) + 1} lines).",
                       changed_paths=[str(path)])


def apply_edit(text: str, old: str, new: str, replace_all: bool) -> tuple[str | None, str, str]:
    """Return (new_text, error_code, error_detail). new_text is None on failure."""
    if old == new:
        return None, "NO_CHANGE", "old_string and new_string are identical."
    if old == "":
        return None, "EMPTY_MATCH", "old_string is empty."
    count = text.count(old)
    if count == 0:
        return None, "NO_MATCH", "old_string was not found in the file."
    if count > 1 and not replace_all:
        return None, "NOT_UNIQUE", f"old_string matches {count} places."
    return (text.replace(old, new) if replace_all else text.replace(old, new, 1)), "", ""


EDIT_HINTS = {
    "NO_MATCH": "Read the file again and copy old_string exactly, including indentation and "
                "line breaks. Do not include the line-number prefix from Read output.",
    "NOT_UNIQUE": "Add more surrounding lines to old_string so it matches exactly one place, "
                  "or set replace_all=true if every occurrence should change.",
    "NO_CHANGE": "Nothing to do; choose a different new_string.",
    "EMPTY_MATCH": "Use Write to create a file, or give a non-empty old_string.",
}


def _load_for_edit(tool: Tool, ctx: ToolContext, call_id: str, file_path: str
                   ) -> tuple[Path, str, str] | ToolResult:
    path = resolve(ctx.root, file_path)
    if not path.exists():
        return tool.fail(call_id, "NOT_FOUND", f"{path} does not exist.",
                         "Use Write to create a new file.")
    err = ctx.session.read_tracker.check_write(path)
    if err:
        return ToolResult(call_id=call_id, ok=False, error=err)
    text = path.read_bytes().decode("utf-8", errors="replace")
    return path, text, detect_newline(text)


def _snippet(text: str, needle: str, context: int = 3) -> str:
    idx = text.find(needle) if needle else -1
    if idx < 0:
        return ""
    start_line = text.count("\n", 0, idx)
    lines = text.splitlines()
    lo = max(0, start_line - context)
    hi = min(len(lines), start_line + needle.count("\n") + context + 1)
    return _number(lines[lo:hi], lo + 1)


class EditTool(Tool):
    name = "Edit"
    description = (
        "Replace an exact string in a file. old_string must match exactly one place unless "
        "replace_all is true; the edit is refused if it matches zero or several places. "
        "The file must have been Read first in this session."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "file_path": {"type": "string"},
            "old_string": {"type": "string"},
            "new_string": {"type": "string"},
            "replace_all": {"type": "boolean", "default": False},
        },
        "required": ["file_path", "old_string", "new_string"],
        "additionalProperties": False,
    }

    async def run(self, args: dict[str, Any], ctx: ToolContext, call_id: str) -> ToolResult:
        loaded = _load_for_edit(self, ctx, call_id, args["file_path"])
        if isinstance(loaded, ToolResult):
            return loaded
        path, text, nl = loaded
        old, new = args["old_string"], args["new_string"]
        if nl == "\r\n":  # model writes \n; keep the file's own line endings
            old, new = old.replace("\r\n", "\n").replace("\n", nl), new.replace("\r\n", "\n").replace("\n", nl)
        result, code, detail = apply_edit(text, old, new, args.get("replace_all", False))
        if result is None:
            return self.fail(call_id, code, f"{path}: {detail}", EDIT_HINTS[code])
        data = result.encode("utf-8")
        token = ctx.session.before_write(path, data)   # checkpoint first (FR-10)
        atomic_write(path, data)
        ctx.session.after_write(path, token)           # confirm checkpoint, update code index
        ctx.session.read_tracker.record(path, data)
        return self.ok(call_id, f"Edited {path}.\n{_snippet(result, new)}", changed_paths=[str(path)])


class MultiEditTool(Tool):
    name = "MultiEdit"
    description = (
        "Apply several exact-string edits to ONE file atomically: they are applied in order in "
        "memory, and if any edit fails nothing is written. Same matching rules as Edit."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "file_path": {"type": "string"},
            "edits": {
                "type": "array",
                "minItems": 1,
                "items": {
                    "type": "object",
                    "properties": {
                        "old_string": {"type": "string"},
                        "new_string": {"type": "string"},
                        "replace_all": {"type": "boolean", "default": False},
                    },
                    "required": ["old_string", "new_string"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["file_path", "edits"],
        "additionalProperties": False,
    }

    async def run(self, args: dict[str, Any], ctx: ToolContext, call_id: str) -> ToolResult:
        loaded = _load_for_edit(self, ctx, call_id, args["file_path"])
        if isinstance(loaded, ToolResult):
            return loaded
        path, text, nl = loaded
        for i, e in enumerate(args["edits"]):
            old, new = e["old_string"], e["new_string"]
            if nl == "\r\n":  # same normalisation as Edit
                old, new = old.replace("\r\n", "\n").replace("\n", nl), new.replace("\r\n", "\n").replace("\n", nl)
            result, code, detail = apply_edit(text, old, new, e.get("replace_all", False))
            if result is None:
                return self.fail(call_id, code,
                                 f"{path}: edit #{i + 1} failed: {detail} No edits were applied.",
                                 EDIT_HINTS[code] + " Fix that edit and resend the whole list.")
            text = result
        data = text.encode("utf-8")
        token = ctx.session.before_write(path, data)   # checkpoint first (FR-10)
        atomic_write(path, data)
        ctx.session.after_write(path, token)           # confirm checkpoint, update code index
        ctx.session.read_tracker.record(path, data)
        return self.ok(call_id, f"Applied {len(args['edits'])} edits to {path}.",
                       changed_paths=[str(path)])


class LSTool(Tool):
    name = "LS"
    description = "List a directory. Directories end with '/'. Hidden entries are included."
    input_schema = {
        "type": "object",
        "properties": {"path": {"type": "string", "description": "Directory; default workspace root"}},
        "additionalProperties": False,
    }
    read_only = True
    concurrency_safe = True
    MAX = 500

    async def run(self, args: dict[str, Any], ctx: ToolContext, call_id: str) -> ToolResult:
        path = resolve(ctx.root, args.get("path", "."))
        if not path.is_dir():
            return self.fail(call_id, "NOT_A_DIRECTORY", f"{path} is not a directory.",
                             "Use Read for files, or Glob to search.")
        entries = sorted(path.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        names = [p.name + ("/" if p.is_dir() else "") for p in entries[: self.MAX]]
        more = f"\n[{len(entries) - self.MAX} more entries not shown]" if len(entries) > self.MAX else ""
        return self.ok(call_id, f"{path}\n" + "\n".join(names) + more)
