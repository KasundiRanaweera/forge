"""Headless / CI frontend (Mode 2, `forge -p`). Never waits for a human.

--output-format text         streamed text on stdout, tool lines on stderr
--output-format json         one JSON object with the result at the end
--output-format stream-json  one JSON event per line (JSONL) as things happen
"""
from __future__ import annotations

import json
import sys
from typing import Any, TextIO

from forge.interface.interface import ExitCode, PermissionReply
from forge.orchestrator.interface import RunResult


class HeadlessFrontend:
    def __init__(self, output_format: str = "text", out: TextIO | None = None,
                 err: TextIO | None = None, auto_approve_plan: bool = True, plan_only: bool = False) -> None:
        self.fmt = output_format
        self.out = out or sys.stdout
        self.err = err or sys.stderr
        self.auto_approve_plan = auto_approve_plan
        self.plan_only = plan_only  # read-only run: ExitPlanMode is answered "do it now", never approved
        self.denied: list[str] = []
        self.events: list[dict[str, Any]] = []

    def emit(self, e: dict[str, Any]) -> None:
        if self.fmt == "stream-json":
            self.out.write(json.dumps(e, ensure_ascii=False, default=str) + "\n")
            self.out.flush()
        elif self.fmt == "text":
            if e["type"] == "text":
                self.out.write(e["text"])
                self.out.flush()
            elif e["type"] == "tool_start":
                self.err.write(f"\n● {e['summary']}\n")
            elif e["type"] == "tool_end" and not e["ok"]:
                self.err.write(f"  ✗ {e['error']}: {e['preview'][:200]}\n")
        else:
            self.events.append(e)
        if e["type"] == "tool_end" and e.get("error") == "PERMISSION_DENIED":
            self.denied.append(e["preview"])

    async def ask_permission(self, tool: str, reason: str, args: dict[str, Any]) -> PermissionReply:
        self.denied.append(f"{tool}: {reason}")
        return "no"  # policy already turns ASK into DENY in headless mode; this is a backstop

    async def review_plan(self, plan: str) -> tuple[str, str]:
        if self.auto_approve_plan:
            self.emit({"type": "plan", "plan": plan, "decision": "auto-approved"})
            return "approve", plan
        if self.plan_only:
            self.emit({"type": "plan", "plan": plan, "decision": "not approved (read-only run)"})
            return "keep", plan
        return "reject", ""

    def finish(self, r: RunResult) -> ExitCode:
        code = exit_code_for(r, bool(self.denied))
        payload = {"type": "result", "success": r.success, "stop_reason": r.stop_reason,
                   "summary": r.summary, "cost_usd": round(r.usage.cost_usd, 5),
                   "exit_code": int(code), "permission_denials": self.denied,
                   "evidence": r.evidence}
        if self.fmt == "json":
            self.out.write(json.dumps(payload, ensure_ascii=False) + "\n")
        elif self.fmt == "stream-json":
            self.emit(payload)
        else:
            self.out.write("\n")
            if not r.success:  # text mode: say why on stderr instead of exiting silently
                self.err.write(f"forge: {r.stop_reason}: {r.summary} (exit {int(code)})\n")
        return code


def exit_code_for(r: RunResult, had_denials: bool) -> ExitCode:
    if r.success:
        return ExitCode.SUCCESS
    return {
        "budget": ExitCode.BUDGET_EXCEEDED, "turn": ExitCode.BUDGET_EXCEEDED,
        "token": ExitCode.BUDGET_EXCEEDED, "interrupted": ExitCode.INTERRUPTED,
        "provider_error": ExitCode.PROVIDER_ERROR, "verification_failed": ExitCode.VERIFICATION_FAILED,
        "disk_full": ExitCode.VERIFICATION_FAILED,
    }.get(r.stop_reason, ExitCode.PERMISSION_DENIED if had_denials else ExitCode.VERIFICATION_FAILED)
