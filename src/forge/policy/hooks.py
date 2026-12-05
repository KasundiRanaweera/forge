"""Layer 4 - Hooks (FR-11): user scripts that run at lifecycle events.

Configured in any settings scope:

    "hooks": {
      "PreToolUse":  [{"matcher": "Bash|Edit", "hooks": [{"type": "command",
                                                           "command": "python .forge/hooks/check.py",
                                                           "timeout": 30}]}],
      "Stop":        [{"hooks": [{"type": "command", "command": "npm run lint"}]}]
    }

Events (7):
  SessionStart      a session begins or resumes            (cannot block)
  UserPromptSubmit  before the user's message is sent      exit 2 -> message rejected
  PreToolUse        before a tool runs (after permission)  exit 2 -> tool call blocked
  PostToolUse       after a tool succeeded                 exit 2 -> feedback shown to the model
  PreCompact        before context compaction              exit 2 -> compaction skipped
  Stop              the agent wants to finish              exit 2 -> it must keep working,
                                                                     with the hook's message
  SubagentStop      a subagent wants to return its summary exit 2 -> feedback sent to the subagent

Protocol: the hook gets one JSON object on stdin (event name, session id, cwd, tool name and
input, ...). Exit 0 = OK (stdout is shown in the transcript); exit 2 = BLOCK, with stderr as
the reason given back to the model; any other exit code = the hook itself failed: reported,
but it does not block. A hook that runs too long is killed and treated as failed.

Hook scripts live in .forge/hooks/, which the policy engine never lets the agent edit (T4).
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

EVENTS = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PreCompact", "Stop",
          "SubagentStop")
BLOCKING_EVENTS = {"UserPromptSubmit", "PreToolUse", "PostToolUse", "PreCompact", "Stop", "SubagentStop"}
BLOCK_EXIT = 2
DEFAULT_TIMEOUT_S = 60


@dataclass
class HookResult:
    blocked: bool = False
    feedback: str = ""                   # stderr of a blocking hook, or stdout notes
    errors: list[str] = field(default_factory=list)


def _matches(matcher: str | None, tool: str | None) -> bool:
    if not matcher or matcher == "*" or tool is None:
        return True
    try:
        return re.fullmatch(matcher, tool) is not None
    except re.error:
        return matcher == tool


class HookRunner:
    def __init__(self, config: dict[str, Any], root: Path, session_id: str = "",
                 emit: Any = None) -> None:
        unknown = set(config) - set(EVENTS)
        if unknown:
            raise ValueError(f"unknown hook event(s): {', '.join(sorted(unknown))}; valid: {', '.join(EVENTS)}")
        self.config = config
        self.root = root
        self.session_id = session_id
        self.emit = emit or (lambda e: None)

    def commands_for(self, event: str, tool: str | None = None) -> list[dict[str, Any]]:
        out = []
        for group in self.config.get(event, []):
            if _matches(group.get("matcher"), tool):
                out += [h for h in group.get("hooks", []) if h.get("type", "command") == "command"]
        return out

    async def fire(self, event: str, payload: dict[str, Any]) -> tuple[bool, str]:
        r = await self.run(event, payload)
        return r.blocked, r.feedback

    async def run(self, event: str, payload: dict[str, Any]) -> HookResult:
        if event not in EVENTS:
            raise ValueError(event)
        hooks = self.commands_for(event, payload.get("tool_name"))
        result = HookResult()
        if not hooks:
            return result
        data = json.dumps({"hook_event_name": event, "session_id": self.session_id,
                           "cwd": str(self.root), **payload}, default=str).encode()
        for h in hooks:
            code, out, err = await self._exec(h["command"], data, float(h.get("timeout", DEFAULT_TIMEOUT_S)))
            self.emit({"type": "hook", "event": event, "command": h["command"], "exit_code": code})
            if code == BLOCK_EXIT and event in BLOCKING_EVENTS:
                result.blocked = True
                result.feedback = (err or out).strip() or f"blocked by hook: {h['command']}"
                return result  # first blocking hook wins
            if code == 0:
                if out.strip():
                    result.feedback += out.strip() + "\n"
            else:
                result.errors.append(f"hook `{h['command']}` failed (exit {code}): {err.strip()[:300]}")
        return result

    async def _exec(self, command: str, data: bytes, limit_s: float) -> tuple[int, str, str]:
        """Run with bash (Git Bash on Windows) so hook commands behave the same everywhere."""
        from forge.sandbox.shell import find_bash
        try:
            argv = [find_bash(), "-c", command]
        except RuntimeError:
            argv = ["cmd", "/c", command] if sys.platform == "win32" else ["sh", "-c", command]
        proc = await asyncio.create_subprocess_exec(
            *argv, cwd=str(self.root), stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            out, err = await asyncio.wait_for(proc.communicate(data), limit_s)
        except TimeoutError:
            proc.kill()
            await proc.wait()
            return -1, "", f"timed out after {limit_s:.0f}s"
        return proc.returncode or 0, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")
