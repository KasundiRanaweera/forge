"""Bash, BashOutput, KillShell (FR-02). All run through the session's PersistentShell."""
from __future__ import annotations

from typing import Any

from forge.core.types import ToolResult
from forge.tools.interface import Tool, ToolContext

DEFAULT_TIMEOUT_MS = 120_000


def _read_only(command: str) -> bool:
    from forge.policy.engine import is_read_only_command
    from forge.policy.shell_ast import analyze
    a = analyze(command)
    return a.safe_to_judge and not a.write_targets and all(is_read_only_command(c) for c in a.commands)
MAX_TIMEOUT_MS = 600_000


class BashTool(Tool):
    name = "Bash"
    description = (
        "Run a command in a persistent bash shell: the working directory and exported variables "
        "carry over between calls. Default timeout 120 s (max 600 s). Set run_in_background for "
        "servers or long jobs, then poll with BashOutput. Prefer Read/Grep/Glob/Edit over cat, "
        "grep, find and sed."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "command": {"type": "string"},
            "timeout": {"type": "integer", "minimum": 1000, "maximum": MAX_TIMEOUT_MS,
                        "description": "Milliseconds"},
            "run_in_background": {"type": "boolean"},
            "description": {"type": "string", "description": "5-10 words on what this does"},
        },
        "required": ["command"],
        "additionalProperties": False,
    }

    async def run(self, args: dict[str, Any], ctx: ToolContext, call_id: str) -> ToolResult:
        if ctx.shell is None:
            return self.fail(call_id, "NO_SHELL", "No shell is available in this context.", "")
        command = args["command"]
        if args.get("run_in_background"):
            job = await ctx.shell.run_background(command)
            return self.ok(call_id, f"Started in background with bash_id={job}. "
                                    "Use BashOutput to read its output, KillShell to stop it.",
                           bash_id=job)
        # Snapshot the working tree around commands that may change files, so /rewind can
        # undo `sed -i`, code generators etc. Read-only commands skip it (it costs a git call).
        snap = None if _read_only(command) else ctx.session.before_shell()
        res = await ctx.shell.run(command, timeout_s=args.get("timeout", DEFAULT_TIMEOUT_MS) / 1000)
        if snap is not None:
            ctx.session.after_shell(snap)
        body = res.stdout or "(no output)"
        tail = f"\n[exit code {res.exit_code}; cwd {res.cwd}]"
        if res.timed_out:
            return self.fail(call_id, "TIMEOUT", f"Command timed out after "
                             f"{args.get('timeout', DEFAULT_TIMEOUT_MS) // 1000}s and was stopped.",
                             "Use a larger timeout, or run_in_background=true for long jobs.",
                             content=body + tail)
        if res.exit_code == 130 and res.stderr.startswith("interrupted"):
            return self.fail(call_id, "INTERRUPTED", "The user interrupted this command.",
                             "Wait for the user's next instruction.", content=body + tail)
        if res.exit_code != 0:
            return self.fail(call_id, "NONZERO_EXIT", f"Command exited with code {res.exit_code}.",
                             "Read the output above to find the cause before retrying.",
                             content=body + tail)
        return self.ok(call_id, body + tail, exit_code=0)


class BashOutputTool(Tool):
    name = "BashOutput"
    description = "Read new output from a background Bash job since the last call, and its status."
    input_schema = {
        "type": "object",
        "properties": {"bash_id": {"type": "string"}},
        "required": ["bash_id"],
        "additionalProperties": False,
    }
    read_only = True

    def __init__(self) -> None:
        self._offsets: dict[str, int] = {}

    async def run(self, args: dict[str, Any], ctx: ToolContext, call_id: str) -> ToolResult:
        job = args["bash_id"]
        try:
            text, code, off = ctx.shell.background_status(job, self._offsets.get(job, 0))
        except KeyError:
            return self.fail(call_id, "UNKNOWN_JOB", f"No background job {job}.",
                             "Use the bash_id returned when the job was started.")
        self._offsets[job] = off
        status = "running" if code is None else f"exited with code {code}"
        return self.ok(call_id, f"[{status}]\n{text or '(no new output)'}")


class KillShellTool(Tool):
    name = "KillShell"
    description = "Stop a background Bash job."
    input_schema = {
        "type": "object",
        "properties": {"bash_id": {"type": "string"}},
        "required": ["bash_id"],
        "additionalProperties": False,
    }

    async def run(self, args: dict[str, Any], ctx: ToolContext, call_id: str) -> ToolResult:
        if await ctx.shell.kill_background(args["bash_id"]):
            return self.ok(call_id, f"Stopped {args['bash_id']}.")
        return self.fail(call_id, "UNKNOWN_JOB", f"No background job {args['bash_id']}.", "")
