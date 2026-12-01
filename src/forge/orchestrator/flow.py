"""Layer 2 - The full multi-agent pipeline as a CrewAI Flow (FR-06, FR-07; ADR-001/002/010).

`forge --workflow "goal"` runs this fixed, reviewable pipeline instead of the free-form loop:

    explore ──▶ plan ──▶ review plan (you) ──approved──▶ implement (parallel worktrees)
                              │                                │
                          rejected                             ▼
                              ▼                  ┌────────▶ verify (tester) ──green──▶ review + security ──▶ report
                           stop                  │             │
                                                 └── fix ◀─red─┘   (until green or max attempts → give up)

CrewAI decides WHICH step runs WHEN (@start / @listen / @router). Each step runs subagents
through SubagentFactory.dispatch, i.e. FORGE's own agent loop, tools and policy engine
(ADR-002), so the safety rules are identical to the interactive mode.
"""
from __future__ import annotations

import asyncio
import os
import re
from typing import Any

from pydantic import BaseModel, PrivateAttr

# CrewAI must not print its own panels (FORGE owns the screen) or phone home.
# NOT OTEL_SDK_DISABLED: that would switch off FORGE's own OpenTelemetry tracing too (FR-17).
for _k, _v in {"CREWAI_DISABLE_TELEMETRY": "true", "CREWAI_TRACING_ENABLED": "false",
               "CREWAI_DISABLE_VERSION_CHECK": "true"}.items():
    os.environ.setdefault(_k, _v)

from crewai.flow.flow import Flow, listen, or_, router, start  # noqa: E402

from forge.core.types import Usage  # noqa: E402
from forge.orchestrator.interface import RunResult  # noqa: E402
from forge.orchestrator.plan import plan_to_todos  # noqa: E402

VERDICT = re.compile(r"VERDICT:\s*(PASS|FAIL)", re.IGNORECASE)


class FlowState(BaseModel):
    goal: str = ""
    findings: str = ""
    plan: str = ""
    packages: list[str] = []
    implement_report: str = ""
    test_report: str = ""
    review_report: str = ""
    attempts: int = 0
    max_fix_attempts: int = 3
    outcome: str = ""


class ForgeFlow(Flow[FlowState]):
    _agent: Any = PrivateAttr(default=None)

    # ---- helpers ---------------------------------------------------------------------------
    async def _ask(self, name: str, task: str) -> str:
        factory = self._agent.env.factory
        spec = factory.specs.get(name)
        if spec is None:
            return f"(no '{name}' subagent defined in .forge/agents)"
        out = await factory.dispatch(spec, task, description=f"workflow: {name}")
        note = f"\n[merge: {out.merge_note}]" if out.merge_note else ""
        return out.summary + note

    def _emit(self, step: str, **kw: Any) -> None:
        self._agent.env.emit({"type": "workflow", "step": step, **kw})

    # ---- steps -----------------------------------------------------------------------------
    @start()
    async def explore(self) -> None:
        self._emit("explore")
        self.state.findings = await self._ask("explorer", (
            f"Goal: {self.state.goal}\n\nMap the code relevant to this goal: files (path:line), how "
            "they connect, existing tests, and the commands to build, lint and test the project."))

    @listen(explore)
    async def plan(self) -> None:
        self._emit("plan")
        self.state.plan = await self._ask("architect", (
            f"Goal: {self.state.goal}\n\nFindings from the explorer:\n{self.state.findings}\n\n"
            "Write the plan. End with a numbered list of INDEPENDENT work packages (each touching "
            "different files where possible) so implementers can work in parallel."))

    @router(plan)
    async def approve(self) -> str:
        decision, text = await self._agent.env.frontend.review_plan(self.state.plan)
        if decision == "reject":
            self.state.outcome = "plan_rejected"
            return "rejected"
        if decision == "edit" and text.strip():
            self.state.plan = text
        todos = plan_to_todos(self.state.plan)
        self.state.packages = [t["content"] for t in todos]
        self._agent.session.set_todos(todos)
        return "approved"

    @listen("approved")
    async def implement(self) -> None:
        self._emit("implement", packages=len(self.state.packages))
        jobs = [self._ask("implementer", (
            f"Overall goal: {self.state.goal}\n\nApproved plan:\n{self.state.plan}\n\n"
            f"YOUR work package (do only this one): {pkg}")) for pkg in self.state.packages]
        reports = await asyncio.gather(*jobs)
        self.state.implement_report = "\n\n".join(
            f"### Package {i + 1}: {p}\n{r}" for i, (p, r) in enumerate(zip(self.state.packages, reports, strict=True)))
        self._agent.session.set_todos([{"content": p, "status": "completed"} for p in self.state.packages])

    @router(or_(implement, "fix"))
    async def verify(self) -> str:
        self._emit("verify", attempt=self.state.attempts + 1)
        self.state.test_report = await self._ask("tester", (
            f"Goal: {self.state.goal}\n\nRun the project's tests (add tests for the new behaviour if "
            "missing). Quote the failing output exactly. End your report with exactly one line: "
            "`VERDICT: PASS` or `VERDICT: FAIL`."))
        m = VERDICT.findall(self.state.test_report)
        if m and m[-1].upper() == "PASS":
            return "green"
        if self.state.attempts >= self.state.max_fix_attempts:
            self.state.outcome = "verification_failed"
            return "give_up"
        return "red"

    @listen("red")
    async def fix(self) -> None:
        self.state.attempts += 1
        self._emit("fix", attempt=self.state.attempts)
        await self._ask("implementer", (
            f"Goal: {self.state.goal}\n\nThe tests fail. Tester report:\n{self.state.test_report}\n\n"
            "Find the cause and fix it. Do not weaken or delete tests."))

    @listen("green")
    async def review(self) -> None:
        self._emit("review")
        reports = await asyncio.gather(
            self._ask("reviewer", f"Goal: {self.state.goal}\nReview the uncommitted changes (`git diff`)."),
            self._ask("security-auditor", "Audit the uncommitted changes (`git diff`) for security issues."))
        self.state.review_report = "\n\n".join(reports)
        self.state.outcome = "success"

    @listen(or_("give_up", "rejected"))
    async def stop(self) -> None:
        self._emit("stop", outcome=self.state.outcome)


async def run_workflow(agent: Any, goal: str, max_fix_attempts: int = 3) -> RunResult:
    from crewai.events.event_listener import EventListener
    from crewai.events.listeners.tracing.utils import set_tui_mode
    set_tui_mode(True)                       # FORGE renders progress itself
    EventListener().formatter.verbose = False
    flow = ForgeFlow()
    flow._agent = agent
    await flow.kickoff_async(inputs={"goal": goal, "max_fix_attempts": max_fix_attempts})
    st = flow.state
    report = (f"# Workflow result: {st.outcome}\n\n## Plan\n{st.plan}\n\n## Implementation\n"
              f"{st.implement_report}\n\n## Tests\n{st.test_report}\n\n## Review\n{st.review_report}")
    usage = Usage(cost_usd=agent.env.spent())
    agent.env.emit({"type": "done", "success": st.outcome == "success", "stop_reason": st.outcome,
                    "cost_usd": round(usage.cost_usd, 5), "turns": st.attempts})
    return RunResult(success=st.outcome == "success", summary=report, usage=usage,
                     stop_reason=st.outcome or "unknown", evidence=[st.test_report])
