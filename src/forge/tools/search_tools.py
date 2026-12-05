"""Glob and Grep (FR-02). Both are backed by ripgrep, which respects .gitignore and is fast
enough for the 1M-LOC / 2 s target. A pure-Python fallback keeps them working without rg."""
from __future__ import annotations

import asyncio
import fnmatch
import json
import os
import re
import shutil
from pathlib import Path
from typing import Any

from forge.core.types import ToolResult
from forge.tools.fsutil import resolve
from forge.tools.interface import Tool, ToolContext

# Never list or search secret files (defence in depth; the policy engine also blocks reading them).
SECRET_GLOBS = ["!.env", "!.env.*", "!*.pem", "!*.key", "!id_rsa*", "!id_ed25519*", "!*.p12", "!.netrc"]
SKIP_DIRS = {".git", ".venv", "node_modules", "__pycache__", ".forge", ".mypy_cache", ".pytest_cache"}


def rg_path() -> str | None:
    return shutil.which("rg")


async def _run_rg(argv: list[str], cwd: Path, cancel: asyncio.Event) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *argv, cwd=str(cwd), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    comm = asyncio.ensure_future(proc.communicate())
    stop = asyncio.ensure_future(cancel.wait())
    done, _ = await asyncio.wait({comm, stop}, return_when=asyncio.FIRST_COMPLETED)
    if stop in done and comm not in done:
        proc.kill()
        await proc.wait()
        comm.cancel()
        return -1, "", "interrupted"
    stop.cancel()
    out, err = comm.result()
    return proc.returncode or 0, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


def _is_secret_name(name: str) -> bool:
    return any(fnmatch.fnmatch(name, g[1:]) for g in SECRET_GLOBS) and not name.endswith(
        (".example", ".sample", ".template"))


def _glob_match(rel: str, pattern: str) -> bool:
    """Like ripgrep's -g: a pattern without '/' matches the file name; '**/' also matches no folder."""
    if "/" not in pattern:
        return fnmatch.fnmatch(rel.rsplit("/", 1)[-1], pattern)
    return fnmatch.fnmatch(rel, pattern) or (pattern.startswith("**/") and _glob_match(rel, pattern[3:]))


# Only the common ripgrep types (`rg --type-list` has about 600); add more if a model needs them.
_TYPES = {"py": "*.py *.pyi", "js": "*.js *.jsx *.mjs *.cjs", "ts": "*.ts *.tsx *.mts *.cts",
          "go": "*.go", "rust": "*.rs", "java": "*.java", "c": "*.c *.h", "cpp": "*.cpp *.cc *.cxx *.hpp *.hh *.h",
          "md": "*.md *.markdown", "markdown": "*.md *.markdown", "json": "*.json", "yaml": "*.yaml *.yml",
          "toml": "*.toml", "txt": "*.txt", "html": "*.html *.htm", "css": "*.css", "sh": "*.sh *.bash"}


def _walk(base: Path) -> list[Path]:
    files = []
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        files.extend(Path(dirpath) / f for f in filenames if not _is_secret_name(f))
    return files


class GlobTool(Tool):
    name = "Glob"
    description = (
        "Find files by glob pattern, e.g. '**/*.py' or 'src/**/test_*.ts'. Respects .gitignore. "
        "Results are sorted by modification time, newest first."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "pattern": {"type": "string"},
            "path": {"type": "string", "description": "Directory to search; default workspace root"},
        },
        "required": ["pattern"],
        "additionalProperties": False,
    }
    read_only = True
    concurrency_safe = True
    MAX = 1000

    async def run(self, args: dict[str, Any], ctx: ToolContext, call_id: str) -> ToolResult:
        base = resolve(ctx.root, args.get("path", "."))
        if not base.is_dir():
            return self.fail(call_id, "NOT_A_DIRECTORY", f"{base} is not a directory.", "")
        pattern = args["pattern"]
        rg = rg_path()
        if rg:
            argv = [rg, "--files", "--hidden", "-g", "!.git"] + [x for g in SECRET_GLOBS for x in ("-g", g)]
            code, out, err = await _run_rg(argv + ["-g", pattern], base, ctx.cancel_event)
            if code not in (0, 1):
                return self.fail(call_id, "GLOB_FAILED", err.strip() or "ripgrep failed",
                                 "Check the glob syntax.")
            paths = [base / line for line in out.splitlines() if line]
        else:
            paths = [p for p in _walk(base) if _glob_match(p.relative_to(base).as_posix(), pattern)]
        paths.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)
        if not paths:
            return self.ok(call_id, "No files found.")
        shown = paths[: self.MAX]
        more = f"\n[{len(paths) - self.MAX} more not shown; narrow the pattern]" if len(paths) > self.MAX else ""
        return self.ok(call_id, "\n".join(str(p) for p in shown) + more)


class GrepTool(Tool):
    name = "Grep"
    description = (
        "Search file contents with a regular expression (ripgrep syntax). output_mode: "
        "'files_with_matches' (default), 'content' (matching lines with line numbers) or 'count'. "
        "Filter with glob (e.g. '*.py') or type (e.g. 'py', 'ts')."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "pattern": {"type": "string"},
            "path": {"type": "string"},
            "glob": {"type": "string"},
            "type": {"type": "string"},
            "output_mode": {"type": "string", "enum": ["files_with_matches", "content", "count"]},
            "case_insensitive": {"type": "boolean"},
            "context": {"type": "integer", "minimum": 0, "maximum": 20},
            "multiline": {"type": "boolean"},
            "head_limit": {"type": "integer", "minimum": 1},
        },
        "required": ["pattern"],
        "additionalProperties": False,
    }
    read_only = True
    concurrency_safe = True
    DEFAULT_HEAD = 500

    async def run(self, args: dict[str, Any], ctx: ToolContext, call_id: str) -> ToolResult:
        base = resolve(ctx.root, args.get("path", "."))
        if not base.exists():
            return self.fail(call_id, "NOT_FOUND", f"{base} does not exist.", "Check the path.")
        mode = args.get("output_mode", "files_with_matches")
        head = args.get("head_limit", self.DEFAULT_HEAD)
        rg = rg_path()
        if rg:
            argv = [rg, "--hidden", "-g", "!.git", "--color=never", "--no-heading"]
            argv += [x for g in SECRET_GLOBS for x in ("-g", g)]
            if args.get("case_insensitive"):
                argv.append("-i")
            if args.get("multiline"):
                argv += ["-U", "--multiline-dotall"]
            if args.get("glob"):
                argv += ["-g", args["glob"]]
            if args.get("type"):
                argv += ["-t", args["type"]]
            if mode == "files_with_matches":
                argv.append("-l")
            elif mode == "count":
                argv.append("-c")
            else:
                argv.append("-n")
                if args.get("context"):
                    argv += ["-C", str(args["context"])]
            argv += ["-e", args["pattern"], str(base)]
            code, out, err = await _run_rg(argv, ctx.root, ctx.cancel_event)
            if code == 1:
                return self.ok(call_id, "No matches found.")
            if code != 0:
                return self.fail(call_id, "GREP_FAILED", err.strip() or "ripgrep failed",
                                 "Check the regex syntax (ripgrep / Rust regex).")
            lines = out.splitlines()
        else:
            if args.get("type") and args["type"] not in _TYPES:  # same answer as real ripgrep
                return self.fail(call_id, "GREP_FAILED", f"unrecognized file type: {args['type']}",
                                 f"Use a glob, or one of these types: {', '.join(_TYPES)}.")
            try:
                lines = self._python_grep(base, args, mode)
            except re.error as e:
                return self.fail(call_id, "GREP_FAILED", f"invalid regex: {e}",
                                 "Fix the regular expression syntax.")
            if not lines:
                return self.ok(call_id, "No matches found.")
        more = f"\n[{len(lines) - head} more lines not shown; refine the search]" if len(lines) > head else ""
        return self.ok(call_id, "\n".join(lines[:head]) + more)

    @staticmethod
    def _python_grep(base: Path, args: dict[str, Any], mode: str) -> list[str]:
        flags = (re.IGNORECASE if args.get("case_insensitive") else 0) | (
            re.DOTALL | re.MULTILINE if args.get("multiline") else 0)
        rx = re.compile(args["pattern"], flags)
        files = [base] if base.is_file() else _walk(base)
        out: list[str] = []
        types = _TYPES[args["type"]].split() if args.get("type") else []
        for f in files:
            rel = f.name if f == base else f.relative_to(base).as_posix()
            if args.get("glob") and not _glob_match(rel, args["glob"]):
                continue
            if types and not any(fnmatch.fnmatch(f.name, t) for t in types):
                continue
            try:
                text = f.read_text("utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            hits = [(i, line) for i, line in enumerate(text.splitlines(), 1) if rx.search(line)]
            if not hits:
                continue
            if mode == "files_with_matches":
                out.append(str(f))
            elif mode == "count":
                out.append(f"{f}:{len(hits)}")
            else:
                out.extend(f"{f}:{i}:{line}" for i, line in hits)
        return out


def to_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False)
