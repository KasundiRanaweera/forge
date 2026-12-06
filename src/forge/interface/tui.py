"""Interactive streaming REPL (Mode 1).

Text streams as it arrives; tool calls show as one line each with ✓ / ✗; the to-do list is
redrawn whenever it changes; Esc stops the agent mid-stream or mid-tool.
"""
from __future__ import annotations

import asyncio
from typing import Any

from rich.console import Console
from rich.markdown import Markdown
from rich.markup import escape
from rich.panel import Panel

from forge.interface.interface import PermissionReply
from forge.interface.keys import EscWatcher

STATUS_ICON = {"pending": "☐", "in_progress": "▶", "completed": "☑"}


class TuiFrontend:
    def __init__(self, console: Console | None = None) -> None:
        self.console = console or Console(highlight=False)
        self.watcher: EscWatcher | None = None
        self._streaming = False

    # ---- rendering -------------------------------------------------------------------------
    def emit(self, e: dict[str, Any]) -> None:
        t = e.get("type")
        if t == "text":
            self._streaming = True
            self.console.print(e["text"], end="", markup=False, soft_wrap=True)
            return
        if self._streaming:
            self.console.print()
            self._streaming = False
        pad = "    " if e.get("agent") else ""        # subagent activity is indented
        who = f"[dim]{e['agent']}:[/dim] " if e.get("agent") else ""
        if t == "tool_start":
            self.console.print(f"{pad}{who}[cyan]● {escape(e['summary'])}[/cyan]", highlight=False)
        elif t == "tool_end":
            if e["ok"]:
                self.console.print(f"{pad}  [green]✓[/green]")
            else:
                self.console.print(f"{pad}  [red]✗ {e['error']}[/red]: {escape(e['preview'][:200])}")
        elif t == "subagent_start":
            self.console.print(f"[blue]▶ subagent {e['agent']}[/blue] {escape(e.get('description', ''))}")
        elif t == "subagent_end":
            ok = "[green]done[/green]" if e["success"] else "[yellow]stopped[/yellow]"
            self.console.print(f"[blue]■ subagent {e['agent']}[/blue] {ok} · ${e['cost_usd']:.4f}")
        elif t == "escalation":
            self.console.print(Panel(escape(e["message"]), title="Merge conflict needs you",
                                     border_style="red", expand=False))
        elif t == "compacted":
            self.console.print(f"[dim]context compacted: {e['messages_before']} → "
                               f"{e['messages_after']} messages[/dim]")
        elif t == "verification":
            colour = "green" if e["passed"] else "red"
            self.console.print(Panel(Markdown(e["markdown"]), title="Verification",
                                     border_style=colour, expand=False))
        elif t == "retry":
            self.console.print(f"[yellow]↻ {e['provider']} busy, retry {e['attempt']} in {e['delay_s']}s[/yellow]")
        elif t == "failover":
            self.console.print(f"[yellow]⇄ switching model: {e['from']} → {e['to']}[/yellow]")
        elif t == "redacted":
            self.console.print(f"[dim]🔒 {e['count']} secret(s) redacted before sending to the model[/dim]")
        elif t == "hook":
            if e["exit_code"] not in (0,):
                self.console.print(f"[dim]hook {e['event']}: `{escape(e['command'])}` exit {e['exit_code']}[/dim]")
        elif t == "mcp":
            self.console.print(f"[dim]MCP server {e['server']}: {e['tools']} tools[/dim]")
        elif t == "workflow":
            self.console.print(f"[bold magenta]── {e['step']} ──[/bold magenta]")
        elif t == "todos":
            self.render_todos(e["todos"])
        elif t == "mode":
            self.console.print(f"[magenta]mode → {e['mode']}[/magenta]")
        elif t in ("usage", "context"):
            pass  # shown by /cost and /context
        elif t == "error":
            self.console.print(f"[red]error: {e['message']}[/red]")
        elif t == "done":
            colour = "green" if e["success"] else "yellow"
            self.console.print(f"[dim][{colour}]{e['stop_reason']}[/{colour}] · {e['turns']} turns · "
                               f"${e['cost_usd']:.4f}[/dim]")

    def render_todos(self, todos: list[dict[str, str]]) -> None:
        lines = []
        for t in todos:
            icon = STATUS_ICON.get(t["status"], "?")
            style = {"completed": "dim strike", "in_progress": "bold"}.get(t["status"], "")
            lines.append(f"[{style}]{icon} {t['content']}[/{style}]" if style else f"{icon} {t['content']}")
        self.console.print(Panel("\n".join(lines) or "(empty)", title="To-do", expand=False))

    # ---- questions -------------------------------------------------------------------------
    async def _input(self, prompt: str) -> str:
        prompt = escape(prompt)  # Rich reads "[y]" in "[y]es" as a style tag and would hide the letter
        if self.watcher:
            with self.watcher.paused():
                return await asyncio.to_thread(self.console.input, prompt)
        return await asyncio.to_thread(self.console.input, prompt)

    async def ask_permission(self, tool: str, reason: str, args: dict[str, Any]) -> PermissionReply:
        detail = args.get("command") or args.get("file_path") or args.get("url") or ""
        self.console.print(Panel(f"[bold]{tool}[/bold] {detail}\n[dim]{reason}[/dim]",
                                 title="Permission needed", border_style="yellow", expand=False))
        while True:
            a = (await self._input("Allow? [y]es / [a]lways this session / [n]o: ")).strip().lower()
            if a in ("y", "yes"):
                return "yes"
            if a in ("a", "always"):
                return "always"
            if a in ("n", "no", ""):
                return "no"

    async def review_plan(self, plan: str) -> tuple[str, str]:
        self.console.print(Panel(Markdown(plan), title="Proposed plan", border_style="cyan"))
        while True:
            a = (await self._input("[a]pprove / [e]dit / [r]eject: ")).strip().lower()
            if a in ("a", "approve", "y"):
                return "approve", plan
            if a in ("e", "edit"):
                return "edit", await self._edit(plan)
            if a in ("r", "reject", "n"):
                fb = await self._input("Feedback for a revised plan (Enter to stop instead): ")
                return "reject", fb

    async def _edit(self, plan: str) -> str:
        from prompt_toolkit import PromptSession
        self.console.print("[dim]Edit the plan. Press Esc then Enter to finish.[/dim]")
        ps: PromptSession[str] = PromptSession()
        if self.watcher:
            with self.watcher.paused():
                return await ps.prompt_async("", default=plan, multiline=True)
        return await ps.prompt_async("", default=plan, multiline=True)
