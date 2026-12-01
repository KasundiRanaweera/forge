"""Layer 3 - dispatcher. Every tool call goes through exactly this path:

    schema validation -> policy check -> (ask user) -> PreToolUse hook -> run -> PostToolUse hook
    -> output truncation -> structured result

Calls marked concurrency_safe that sit next to each other in one turn run in parallel
(asyncio.gather); anything that writes runs on its own, in the order the model gave.
"""
from __future__ import annotations

import asyncio
import errno
import json
import time
from collections.abc import Awaitable, Callable
from typing import Any, Literal

import jsonschema

from forge.core.types import Decision, ToolCall, ToolError, ToolResult
from forge.state.telemetry import set_attrs, span
from forge.tools.interface import Tool, ToolContext, ToolRegistry

PermissionReply = Literal["yes", "always", "no"]
AskFn = Callable[[str, str, dict[str, Any]], Awaitable[PermissionReply]]
EmitFn = Callable[[dict[str, Any]], None]

MAX_RESULT_CHARS = 30_000  # bigger outputs are cut to head+tail; full copy saved (FR-08)


def summarize_call(name: str, args: dict[str, Any]) -> str:
    for key in ("command", "file_path", "pattern", "url", "path", "bash_id"):
        if key in args:
            return f"{name}({str(args[key])[:200]})"
    return name


class ToolRuntime:
    def __init__(self, registry: ToolRegistry, policy: Any, ctx: ToolContext,
                 ask: AskFn, emit: EmitFn | None = None, hooks: Any = None) -> None:
        self.registry = registry
        self.policy = policy
        self.ctx = ctx
        self.ask = ask
        self.emit = emit or (lambda e: None)
        self.hooks = hooks  # Layer 4 HookRunner, wired in Step 4 (FR-11)
        self.timings_ms: list[float] = []  # dispatch overhead, for the <=50 ms p95 NFR

    # ---- public ----------------------------------------------------------------------------
    async def dispatch(self, calls: list[ToolCall]) -> list[ToolResult]:
        results: list[ToolResult] = []
        for batch in self._batches(calls):
            if self.ctx.cancel_event.is_set():
                results += [self._interrupted(c.id) for c in batch]
                continue
            if len(batch) == 1:
                results.append(await self._run_one(batch[0]))
            else:
                results += await asyncio.gather(*(self._run_one(c) for c in batch))
        return results

    def _batches(self, calls: list[ToolCall]) -> list[list[ToolCall]]:
        """Group consecutive concurrency-safe calls; every other call is a batch of one."""
        batches: list[list[ToolCall]] = []
        for c in calls:
            if self._is_safe(c) and batches and all(self._is_safe(x) for x in batches[-1]):
                batches[-1].append(c)
            else:
                batches.append([c])
        return batches

    def _is_safe(self, call: ToolCall) -> bool:
        tool = self.registry.get(call.name)
        return tool is not None and tool.concurrency_safe

    # ---- one call --------------------------------------------------------------------------
    async def _run_one(self, call: ToolCall) -> ToolResult:
        t0 = time.perf_counter()
        self.emit({"type": "tool_start", "id": call.id, "name": call.name, "args": call.arguments,
                   "summary": summarize_call(call.name, call.arguments)})
        with span("forge.tool", tool=call.name, call_id=call.id, summary=summarize_call(call.name, call.arguments)) as s:
            result = await self._checked_run(call, t0)
            set_attrs(s, ok=result.ok, error=result.error.code if result.error else "")
        result = self._truncate(result)
        self.emit({"type": "tool_end", "id": call.id, "name": call.name, "ok": result.ok,
                   "error": result.error.code if result.error else None,
                   "preview": (result.content or (result.error.message if result.error else ""))[:300]})
        return result

    async def _checked_run(self, call: ToolCall, t0: float) -> ToolResult:
        tool = self.registry.get(call.name)
        if tool is None:
            return self._err(call.id, "UNKNOWN_TOOL", f"There is no tool named {call.name}.",
                             "Available tools: " + ", ".join(self.registry.names()))
        try:
            jsonschema.validate(call.arguments, tool.input_schema)
        except jsonschema.ValidationError as e:
            where = "/".join(str(p) for p in e.absolute_path) or "(root)"
            return self._err(call.id, "INVALID_INPUT", f"{where}: {e.message}",
                             f"Fix the arguments to match the schema: {json.dumps(tool.input_schema)}")

        verdict = self.policy.check(call.name, call.arguments)
        if verdict.decision == Decision.DENY:
            return self._err(call.id, "PERMISSION_DENIED", verdict.reason,
                             "This action is blocked by policy. Do not retry it or work around it; "
                             "choose another approach or explain to the user what you need.")
        if verdict.decision == Decision.ASK:
            reply = await self.ask(call.name, verdict.reason, call.arguments)
            if reply == "no":
                return self._err(call.id, "USER_DENIED", "The user declined this action.",
                                 "Do not retry it. Ask the user how they want to proceed.")
            if reply == "always":
                self.policy.allow_for_session(call.name, call.arguments)

        if self.hooks:
            blocked, feedback = await self.hooks.fire("PreToolUse", {
                "tool_name": call.name, "tool_input": call.arguments})
            if blocked:
                return self._err(call.id, "HOOK_BLOCKED", feedback or "Blocked by a PreToolUse hook.",
                                 "Adjust the action according to the hook's feedback.")

        self.timings_ms.append((time.perf_counter() - t0) * 1000)
        result = await self._run_cancellable(tool, call)

        if self.hooks and result.ok:
            blocked, feedback = await self.hooks.fire("PostToolUse", {
                "tool_name": call.name, "tool_input": call.arguments,
                "tool_response": result.content[:10_000]})
            if blocked and feedback:
                result.content += f"\n[PostToolUse hook feedback]\n{feedback}"
        return result

    async def _run_cancellable(self, tool: Tool, call: ToolCall) -> ToolResult:
        """Race the tool against the Esc event. Bash gets a chance to stop cleanly (SIGINT);
        other tools are cancelled at their next await. File writes contain no await, so a
        cancel can never leave a half-written file."""
        task = asyncio.ensure_future(tool.run(call.arguments, self.ctx, call.id))
        stop = asyncio.ensure_future(self.ctx.cancel_event.wait())
        try:
            done, _ = await asyncio.wait({task, stop}, return_when=asyncio.FIRST_COMPLETED)
            if task in done:
                return self._finish(task, call.id)
            if call.name == "Bash" and self.ctx.shell is not None:
                await self.ctx.shell.interrupt()
                try:
                    return self._finish_interrupted(await asyncio.wait_for(task, 5), call.id)
                except TimeoutError:
                    pass
            task.cancel()
            try:
                await task
            except BaseException:  # noqa: BLE001 - we only need it stopped
                pass
            return self._interrupted(call.id)
        finally:
            stop.cancel()

    def _finish(self, task: asyncio.Future, call_id: str) -> ToolResult:
        try:
            return task.result()
        except OSError as e:
            if e.errno == errno.ENOSPC:  # chaos: disk full. atomic_write left the old file intact
                return self._err(call_id, "DISK_FULL", f"No space left on the device: {e}",
                                 "Nothing was changed. Tell the user the disk is full; do not retry.")
            return self._err(call_id, "TOOL_CRASHED", f"{type(e).__name__}: {e}",
                             "This is an internal error in the tool. Try a different approach.")
        except Exception as e:  # noqa: BLE001 - a tool bug must not crash the loop
            return self._err(call_id, "TOOL_CRASHED", f"{type(e).__name__}: {e}",
                             "This is an internal error in the tool. Try a different approach.")

    def _finish_interrupted(self, result: ToolResult, call_id: str) -> ToolResult:
        if result.error is None:
            result.ok = False
            result.error = ToolError("INTERRUPTED", "The user interrupted this action.",
                                     "Wait for the user's next instruction.")
        return result

    # ---- helpers ---------------------------------------------------------------------------
    def _truncate(self, r: ToolResult) -> ToolResult:
        if len(r.content) <= MAX_RESULT_CHARS:
            return r
        path = self.ctx.outputs_dir / f"{r.call_id}.txt"
        path.write_text(r.content, encoding="utf-8")
        half = MAX_RESULT_CHARS // 2
        omitted = len(r.content) - MAX_RESULT_CHARS
        r.content = (f"{r.content[:half]}\n\n[... {omitted} characters omitted. Full output saved to "
                     f"{path}; use Read with offset/limit to see it ...]\n\n{r.content[-half:]}")
        r.truncated = True
        r.full_output_ref = str(path)
        return r

    @staticmethod
    def _err(call_id: str, code: str, msg: str, hint: str) -> ToolResult:
        return ToolResult(call_id=call_id, ok=False, error=ToolError(code, msg, hint))

    def _interrupted(self, call_id: str) -> ToolResult:
        return self._err(call_id, "INTERRUPTED", "Not run: the user interrupted.",
                         "Wait for the user's next instruction.")


def default_tools() -> list[Tool]:
    from forge.tools.file_tools import EditTool, LSTool, MultiEditTool, ReadTool, WriteTool
    from forge.tools.misc_tools import ExitPlanModeTool, TodoWriteTool, WebFetchTool
    from forge.tools.search_tools import GlobTool, GrepTool
    from forge.tools.shell_tools import BashOutputTool, BashTool, KillShellTool
    return [ReadTool(), WriteTool(), EditTool(), MultiEditTool(), LSTool(), GlobTool(), GrepTool(),
            BashTool(), BashOutputTool(), KillShellTool(), WebFetchTool(), TodoWriteTool(),
            ExitPlanModeTool()]
