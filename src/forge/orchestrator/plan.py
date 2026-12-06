"""FR-05 Plan mode.

1. The session starts in PermissionMode.PLAN: the policy engine lets only read-only actions through.
2. The model explores, then calls ExitPlanMode(plan).
3. The user approves, edits or rejects the plan (Frontend.review_plan).
   - approve / edit: the plan's numbered steps become the live to-do list, and the mode switches
     to the write mode the user picked (default accept-edits). Only now can anything change.
   - reject with feedback: stay in plan mode; the feedback goes back to the model to revise.
   - reject without feedback: the run stops.
"""
from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from typing import Any

from forge.core.types import PermissionMode, ToolError, ToolResult

ReviewFn = Callable[[str], Awaitable[tuple[str, str]]]  # plan -> (decision, text)

_NUMBERED = re.compile(r"^\s*(\d+)[.)]\s+(.+?)\s*$")
_CHECKBOX = re.compile(r"^\s*[-*]\s+\[[ xX]?\]\s+(.+?)\s*$")


def plan_to_todos(plan: str) -> list[dict[str, str]]:
    """Use the LAST numbered list in the plan (the step list); fall back to checkboxes."""
    lists: list[list[str]] = []
    current: list[str] = []
    for line in plan.splitlines():
        m = _NUMBERED.match(line)
        if m:
            current.append(_clean(m.group(2)))
        elif line.strip() and not line.startswith((" ", "\t")) and current:
            lists.append(current)
            current = []
    if current:
        lists.append(current)
    steps = lists[-1] if lists else [_clean(m.group(1)) for ln in plan.splitlines()
                                     if (m := _CHECKBOX.match(ln))]
    if not steps:
        steps = ["Carry out the approved plan"]
    return [{"content": s, "status": "pending"} for s in steps]


def _clean(text: str) -> str:
    """Drop Markdown emphasis, but keep code spans and snake_case names (test_store.py) intact."""
    parts = re.split(r"`([^`]*)`", text)  # odd indexes are code spans: kept as written
    for i in range(0, len(parts), 2):
        parts[i] = re.sub(r"\*{1,2}|(?<!\w)_{1,2}(?=\w)|(?<=\w)_{1,2}(?!\w)", "", parts[i])
    return "".join(parts).strip()


class PlanController:
    def __init__(self, session: Any, policy: Any, review: ReviewFn,
                 after_approval: PermissionMode = PermissionMode.ACCEPT_EDITS) -> None:
        self.session = session
        self.policy = policy
        self.review = review
        self.after_approval = after_approval
        self.approved_plan: str | None = None

    async def submit(self, plan: str, call_id: str) -> ToolResult:
        if self.policy.mode != PermissionMode.PLAN:
            return ToolResult(call_id, False, error=ToolError(
                "NOT_IN_PLAN_MODE", "ExitPlanMode is only used in plan mode.",
                "Carry on with the work; use TodoWrite to track steps."))
        decision, text = await self.review(plan)
        if decision == "keep":  # headless read-only run: no one can approve, so stay in plan mode
            return ToolResult(call_id, False, error=ToolError(
                "NO_APPROVER", "Nobody can approve a plan in this headless read-only run.",
                "Do the task now with read-only tools and give your full answer as your final message."))
        if decision in ("approve", "edit"):
            final = text if decision == "edit" and text.strip() else plan
            self.approved_plan = final
            self.policy.set_mode(self.after_approval)
            self.session.emit({"type": "mode", "mode": self.after_approval.value})
            if getattr(self.session, "recorder", None):
                self.session.recorder.log({"type": "mode", "mode": self.after_approval.value})
                self.session.recorder.log({"type": "plan", "plan": final})
            todos = plan_to_todos(final)
            if todos:
                todos[0]["status"] = "in_progress"
            self.session.set_todos(todos)
            edited = " The user edited it; follow the edited version below." if decision == "edit" else ""
            return ToolResult(call_id, True, content=(
                f"The user approved the plan.{edited} Permission mode is now "
                f"{self.after_approval.value}. Work through the to-do list in order and keep it "
                f"updated with TodoWrite.\n\n<approved_plan>\n{final}\n</approved_plan>"))
        if text.strip():
            return ToolResult(call_id, False, error=ToolError(
                "PLAN_REJECTED", f"The user rejected the plan with this feedback: {text}",
                "Stay in plan mode, address the feedback, and submit a revised plan."))
        self.session.stop_requested = "plan_rejected"
        return ToolResult(call_id, False, error=ToolError(
            "PLAN_REJECTED", "The user rejected the plan.", "Stop and wait for the user."))
