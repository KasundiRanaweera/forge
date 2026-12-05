"""Layer 2 - the agent loop (FR-01). Our own code, not CrewAI's executor (ADR-002).

    while not done:
        stream one model turn            (text goes straight to the UI)
        if the model made no tool calls -> done
        run the tool calls               (parallel where safe; via the ToolRuntime chokepoint)
        append results to history
        check turn / token / dollar limits

Esc sets `cancel_event`:
  - during streaming: the stream is cancelled, any partial tool calls are dropped, and the
    partial text is kept so history stays valid;
  - during tools: the runtime stops the running tool (SIGINT for Bash) and returns an
    INTERRUPTED result for every call, so every tool_use still has a matching tool_result.
The next `run()` call continues from the same, consistent history.

Every message added to history is also written to the session log (FR-10), and before each
model call the context engine may compact old turns (FR-08).

When the model says it is finished (a turn with no tool calls):
  1. if files changed during this run, FORGE runs the project's checks (FR-13); on failure
     the output goes back to the model and the loop continues (at most N rounds);
  2. the `Stop` hook runs (FR-11); exit code 2 also sends the model back to work.
The final report quotes the check output as evidence.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from forge.core.types import Limits, Message, ToolCall, Usage
from forge.llm.interface import Provider, ProviderError
from forge.llm.prices import cost
from forge.orchestrator.interface import RunResult
from forge.state.telemetry import set_attrs, span
from forge.tools.runtime import ToolRuntime

EmitFn = Callable[[dict[str, Any]], None]


class AgentLoop:
    def __init__(self, provider: Provider, model: str, runtime: ToolRuntime,
                 system_prompt: Callable[[], str] | str, limits: Limits | None = None,
                 emit: EmitFn | None = None, max_output_tokens: int = 8192,
                 context: Any = None) -> None:
        self.provider = provider
        self.model = model
        self.runtime = runtime
        self._system = system_prompt
        self.limits = limits or Limits()
        self.emit = emit or (lambda e: None)
        self.max_output_tokens = max_output_tokens
        self.context = context    # context.engine.ContextEngine (optional in unit tests)
        self.policy: Any = None   # set by app.build_loop (used by the CLI and subagents)
        self.hooks: Any = None    # policy.hooks.HookRunner (FR-11)
        self.verifier: Any = None  # orchestrator.verify.Verifier (FR-13), main agent only
        self.last_verification: Any = None
        self.max_stop_hook_rounds = 3
        self._changed = False     # did any file change during the current run?
        self.session.change_listeners.append(self._mark_changed)
        self.extra_cost: Callable[[], float] = lambda: 0.0  # subagent spend, counted in the cap
        self.history: list[Message] = []
        self.usage = Usage()
        self.cost_by_model: dict[str, float] = {}  # for /cost
        self.agent_name = "main"  # set to the subagent's name for subagents (telemetry)
        self.turns = 0            # total over the session
        self._run_start_turn = 0  # max_turns applies per run (per user message)
        self._last_turn_cost = 0.0

    @property
    def cancel_event(self) -> asyncio.Event:
        return self.runtime.ctx.cancel_event

    @property
    def session(self) -> Any:
        return self.runtime.ctx.session

    def system_prompt(self) -> str:
        return self._system() if callable(self._system) else self._system

    def _mark_changed(self, paths: list[Any]) -> None:
        self._changed = True

    def _add(self, m: Message) -> None:
        """Append to history AND to the durable session log.

        If the log cannot be written (disk full), FORGE must not carry on changing files without
        a record it could recover from, so the run is stopped after this step (chaos: disk full)."""
        self.history.append(m)
        if self.session.recorder:
            try:
                self.session.recorder.log_message(m)
            except OSError as e:
                if not self.session.stop_requested:
                    self.emit({"type": "error", "message": f"cannot write the session log ({e}); stopping safely"})
                self.session.stop_requested = "disk_full"

    def interrupt(self) -> None:
        """Esc / Ctrl+C. Safe to call from any thread via loop.call_soon_threadsafe."""
        self.cancel_event.set()

    # ---- main loop -------------------------------------------------------------------------
    async def run(self, user_message: str, reset_cancel: bool = True) -> RunResult:
        """One user message, as one `forge.run` span (FR-17); see the module docstring."""
        with span("forge.run", agent=self.agent_name, goal=user_message[:200]) as s:
            r = await self._run(user_message, reset_cancel)
            set_attrs(s, success=r.success, stop_reason=r.stop_reason, cost_usd=round(r.usage.cost_usd, 6),
                      turns=self.turns - self._run_start_turn)
            return r

    async def _run(self, user_message: str, reset_cancel: bool) -> RunResult:
        if reset_cancel:  # subagents share the main Esc event and must not clear it
            self.cancel_event.clear()
        self.session.stop_requested = ""
        self._run_start_turn = self.turns
        self._changed = False
        verify_rounds = stop_rounds = subagent_stop_rounds = 0
        if self.hooks:
            hr = await self.hooks.run("UserPromptSubmit", {"prompt": user_message})
            if hr.blocked:
                self.emit({"type": "error", "message": f"prompt blocked by hook: {hr.feedback}"})
                return self._result(False, "prompt_blocked", hr.feedback, "")
            if hr.feedback:
                user_message += f"\n\n[context added by UserPromptSubmit hook]\n{hr.feedback}"
        if self.session.recorder:
            self.session.recorder.new_turn(len(self.history))
        self._add(Message("user", user_message))
        final_text = ""
        while True:
            stop = self._limit_reached()
            if stop:
                return self._result(False, stop, f"Stopped: {stop} limit reached.", final_text)
            self.turns += 1
            with span("forge.turn", agent=self.agent_name, turn=self.turns, model=self.model) as ts:
                try:
                    if self.context:
                        await self.context.maybe_compact(self)
                    text, calls, usage, answered_by = await self._stream_turn()
                except asyncio.CancelledError:
                    return self._result(False, "interrupted", "Interrupted by user.", final_text)
                except ProviderError as e:
                    self.emit({"type": "error", "message": str(e)})
                    return self._result(False, "provider_error", f"Model provider error: {e}", final_text)
                self._account(usage, answered_by)
                set_attrs(ts, model=answered_by, input_tokens=usage.input_tokens, output_tokens=usage.output_tokens,
                          cache_read_tokens=usage.cache_read_tokens, cost_usd=round(usage.cost_usd, 6),
                          tool_calls=len(calls))
                if self.cancel_event.is_set():
                    # Esc during streaming: keep only the text the user already saw.
                    if text:
                        self._add(Message("assistant", text + "\n[interrupted by user]"))
                    return self._result(False, "interrupted", "Interrupted by user.", final_text)

                self._add(Message("assistant", text, tool_calls=calls))
                final_text = text or final_text
                if self.session.stop_requested == "disk_full":
                    # don't run tools we can't record; answer each call so history stays valid
                    for c in calls:
                        self.history.append(Message("tool", tool_result=self.runtime._interrupted(c.id)))
                    return self._result(False, "disk_full", "Stopped: the disk is full.", final_text)
                if not calls:
                    # ---- self-verification (FR-13) ----
                    report = None
                    if self.verifier and self._changed and self.verifier.commands:
                        report = await self.verifier.run(self.runtime)
                        self.last_verification = report
                        self.emit({"type": "verification", "passed": report.passed,
                                   "markdown": report.markdown()})
                        if not report.passed and report.ran_anything:
                            if verify_rounds < self.verifier.max_rounds and not self.cancel_event.is_set():
                                verify_rounds += 1
                                self._add(Message("user", self.verifier.feedback(report)))
                                continue
                            return self._result(False, "verification_failed",
                                                f"{text}\n\n## Verification (still failing)\n{report.markdown()}",
                                                final_text, report.evidence())
                    # ---- Stop hook (FR-11) ----
                    if self.hooks and self.agent_name == "main" and stop_rounds < self.max_stop_hook_rounds:
                        hr = await self.hooks.run("Stop", {"last_message": text})
                        if hr.blocked:
                            stop_rounds += 1
                            self._add(Message("user", f"[Stop hook] You are not done yet: {hr.feedback}"))
                            continue
                    if self.hooks and self.agent_name != "main":
                        hr = await self.hooks.run("SubagentStop", {
                            "agent_name": self.agent_name, "last_message": text,
                        })
                        if hr.blocked:
                            if subagent_stop_rounds >= self.max_stop_hook_rounds:
                                return self._result(False, "subagent_stop_blocked", hr.feedback, final_text)
                            subagent_stop_rounds += 1
                            self._add(Message("user", f"[SubagentStop hook] You are not done yet: {hr.feedback}"))
                            continue
                    summary = text + (f"\n\n## Verification\n{report.markdown()}" if report else "")
                    return self._result(True, "done", summary, final_text,
                                        report.evidence() if report else [])

                results = await self.runtime.dispatch(calls)
                for r in results:
                    self._add(Message("tool", tool_result=r))
                if self.cancel_event.is_set():
                    return self._result(False, "interrupted", "Interrupted by user.", final_text)
                if self.session.stop_requested:
                    return self._result(False, self.session.stop_requested,
                                        "Stopped: " + self.session.stop_requested.replace("_", " "), final_text)

    async def _stream_turn(self) -> tuple[str, list[ToolCall], Usage, str]:
        """Stream one assistant turn; raise CancelledError if Esc arrives first."""
        text_parts: list[str] = []
        calls: list[ToolCall] = []
        usage = Usage()
        answered_by = self.model

        async def consume() -> None:
            nonlocal usage, answered_by
            async for ev in self.provider.stream(self.model, self.system_prompt(), self.history,
                                                 self.runtime.registry.schemas(), self.max_output_tokens):
                if ev.kind == "text" and ev.text:
                    text_parts.append(ev.text)
                    self.emit({"type": "text", "text": ev.text})
                elif ev.kind == "tool_call" and ev.tool_call:
                    calls.append(ev.tool_call)
                elif ev.kind == "done":
                    usage = ev.usage
                    answered_by = ev.model or self.model

        task = asyncio.ensure_future(consume())
        stop = asyncio.ensure_future(self.cancel_event.wait())
        try:
            done, _ = await asyncio.wait({task, stop}, return_when=asyncio.FIRST_COMPLETED)
            if task not in done:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                return "".join(text_parts), [], usage, answered_by  # partial calls are dropped
            task.result()  # re-raise ProviderError
            return "".join(text_parts), calls, usage, answered_by
        finally:
            stop.cancel()

    # ---- limits & accounting ---------------------------------------------------------------
    def _account(self, u: Usage, model: str = "") -> None:
        model = model or self.model
        u.cost_usd = cost(model, u)   # priced at the model that actually answered
        self.cost_by_model[model] = self.cost_by_model.get(model, 0.0) + u.cost_usd
        self._last_turn_cost = u.cost_usd
        self.usage.add(u)
        self.emit({"type": "usage", "turn": self.turns, "cost_usd": round(self.usage.cost_usd, 5),
                   "input_tokens": self.usage.input_tokens, "output_tokens": self.usage.output_tokens,
                   "cache_hit_rate": round(self.usage.cache_hit_rate, 3)})

    def _limit_reached(self) -> str:
        if self.turns - self._run_start_turn >= self.limits.max_turns:
            return "turn"
        tokens = self.usage.input_tokens + self.usage.output_tokens + self.usage.cache_read_tokens
        if tokens >= self.limits.max_tokens:
            return "token"
        # Hard dollar cap: stop if the NEXT turn (estimated as the last one) would cross it.
        if self.usage.cost_usd + self.extra_cost() + self._last_turn_cost > self.limits.max_cost_usd:
            return "budget"
        return ""

    def _result(self, success: bool, reason: str, summary: str, final_text: str,
                evidence: list[str] | None = None) -> RunResult:
        r = RunResult(success=success, summary=summary if not success else (summary or final_text),
                      usage=self.usage, stop_reason=reason, evidence=evidence or [])
        self.emit({"type": "done", "success": success, "stop_reason": reason,
                   "cost_usd": round(self.usage.cost_usd, 5), "turns": self.turns})
        return r
