"""`forge` entry point: interactive REPL, or headless with -p.

    forge                              interactive session
    forge "goal"                       interactive, starting with a goal
    forge -p "goal" --output-format stream-json      headless / CI (FR-14)
    forge --workflow "goal"            fixed CrewAI pipeline: explore→plan→implement→verify→review
    forge --resume [SESSION_ID]        continue a session, even after kill -9 (FR-10)
"""
from __future__ import annotations

import argparse
import asyncio
import os
import signal
import sys
from pathlib import Path
from typing import Any

from forge import __version__
from forge.core.types import Limits, PermissionMode
from forge.interface.interface import ExitCode
from forge.llm.interface import ProviderError

HELP = """Commands:
  /mode <ask|accept-edits|plan>   change permission mode
  /plan                           switch to plan mode (read-only until you approve a plan)
  /todos                          show the to-do list
  /cost                           tokens, cache hit rate and cost so far
  /context                        how full the context window is; /context compact to compact now
  /rewind [N]                     list turns, or undo files + conversation back to before turn N
  /remember [--user|--local] TXT  add a note to FORGE.md (project by default)
  /agents                         list subagents from .forge/agents
  /index                          code index status
  /help                           this help
  /exit                           quit
Press Esc while FORGE is working to interrupt it."""


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="forge", description="Autonomous multi-agent coding CLI")
    p.add_argument("goal", nargs="?", help="Goal in natural language (interactive mode)")
    p.add_argument("-p", "--print", dest="headless_goal", metavar="GOAL",
                   help="Headless/CI mode: run GOAL unattended and exit (FR-14)")
    p.add_argument("--output-format", choices=["text", "json", "stream-json"], default="text")
    p.add_argument("--permission-mode", choices=[m.value for m in PermissionMode], default=None)
    p.add_argument("--resume", nargs="?", const="latest", metavar="SESSION_ID",
                   help="Resume a session, including one killed with kill -9 (FR-10)")
    p.add_argument("--workflow", action="store_true",
                   help="Run the fixed multi-agent pipeline (CrewAI Flow) for the goal")
    p.add_argument("--max-turns", type=int, default=50)
    p.add_argument("--max-cost", type=float, default=0.60, help="Hard budget cap in USD (FR-15)")
    p.add_argument("--model", help="Override model, e.g. anthropic:claude-sonnet-4-5 or openai:gpt-4.1")
    p.add_argument("--mcp-server", action="store_true", help="Expose FORGE tools as an MCP server")
    p.add_argument("--version", action="version", version=f"forge {__version__}")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.permission_mode == PermissionMode.BYPASS.value:
        from forge.sandbox.detect import running_in_container
        if not running_in_container():
            print("forge: bypass mode is refused outside a container (FR-04)", file=sys.stderr)
            return ExitCode.USAGE_ERROR
    if args.model:
        os.environ["FORGE_MODEL"] = args.model
    limits = Limits(max_turns=args.max_turns, max_cost_usd=args.max_cost)
    try:
        if args.headless_goal:
            return asyncio.run(run_headless(args, limits))
        return asyncio.run(run_interactive(args, limits))
    except ProviderError as e:
        print(f"forge: {e}", file=sys.stderr)
        return ExitCode.USAGE_ERROR
    except KeyboardInterrupt:
        return ExitCode.INTERRUPTED


async def run_headless(args: argparse.Namespace, limits: Limits) -> int:
    from forge.interface.headless import HeadlessFrontend
    from forge.orchestrator.app import build_agent, find_root
    fe = HeadlessFrontend(args.output_format)
    mode = PermissionMode(args.permission_mode or "accept-edits")
    agent = build_agent(find_root(Path.cwd()), fe, mode, limits, headless=True, resume=args.resume)
    for note in agent.resume_notes:
        fe.emit({"type": "resume", "note": note})
    loop = asyncio.get_running_loop()
    try:
        loop.add_signal_handler(signal.SIGINT, agent.loop.interrupt)
    except (NotImplementedError, RuntimeError):
        pass  # Windows: KeyboardInterrupt is handled in main()
    try:
        if args.workflow:
            from forge.orchestrator.flow import run_workflow
            result = await run_workflow(agent, args.headless_goal)
        else:
            result = await agent.loop.run(args.headless_goal)
    finally:
        await agent.close()
    return int(fe.finish(result))


async def run_interactive(args: argparse.Namespace, limits: Limits) -> int:
    from prompt_toolkit import PromptSession
    from prompt_toolkit.patch_stdout import patch_stdout

    from forge.interface.keys import EscWatcher
    from forge.interface.tui import TuiFrontend
    from forge.orchestrator.app import build_agent, find_root

    fe = TuiFrontend()
    root = find_root(Path.cwd())
    agent = build_agent(root, fe, PermissionMode(args.permission_mode or "ask"), limits,
                        resume=args.resume)
    mode = PermissionMode(args.permission_mode or agent.settings.permission_mode)
    try:
        agent.policy.set_mode(mode)
    except PermissionError as e:
        fe.console.print(f"[red]{e}; using ask mode[/red]")
    aio = asyncio.get_running_loop()
    watcher = EscWatcher(lambda: aio.call_soon_threadsafe(agent.loop.interrupt))
    fe.watcher = watcher
    fe.console.print(f"[bold]FORGE {__version__}[/bold] · {root} · mode [magenta]{agent.policy.mode.value}"
                     f"[/magenta] · session {agent.recorder.session_id} · /help, Esc to interrupt")
    for note in agent.resume_notes:
        fe.console.print(f"[yellow]resume: {note}[/yellow]")
    if args.resume:
        fe.console.print(f"[green]resumed {len(agent.loop.history)} messages[/green]")
    prompt: PromptSession[str] = PromptSession()
    pending = args.goal
    try:
        while True:
            if pending:
                text, pending = pending, None
            else:
                try:
                    with patch_stdout():
                        text = (await prompt.prompt_async("› ")).strip()
                except (EOFError, KeyboardInterrupt):
                    break
            if not text:
                continue
            if text.startswith("/"):
                if await handle_slash(text, agent, fe) == "exit":
                    break
                continue
            watcher.start()
            try:
                if args.workflow:
                    from forge.orchestrator.flow import run_workflow
                    r = await run_workflow(agent, text)
                    fe.console.print(r.summary, markup=False)
                else:
                    await agent.loop.run(text)
            finally:
                watcher.stop()
    finally:
        await agent.close()
    return ExitCode.SUCCESS


async def handle_slash(text: str, agent: Any, fe: Any) -> str:
    cmd, _, rest = text[1:].partition(" ")
    rest = rest.strip()
    say = fe.console.print
    if cmd in ("exit", "quit"):
        return "exit"
    if cmd == "help":
        say(HELP)
    elif cmd in ("mode", "plan"):
        target = "plan" if cmd == "plan" else rest
        try:
            agent.policy.set_mode(PermissionMode(target))
            fe.emit({"type": "mode", "mode": target})
            if getattr(agent, "recorder", None):
                agent.recorder.log({"type": "mode", "mode": target})
        except (ValueError, PermissionError) as e:
            say(f"[red]{e}[/red]")
    elif cmd == "todos":
        fe.render_todos(agent.session.todos)
    elif cmd == "cost":
        u = agent.loop.usage
        sub = agent.env.factory.spent_usd if getattr(agent, "env", None) and agent.env.factory else 0.0
        say(f"input {u.input_tokens:,} · output {u.output_tokens:,} · cache read "
            f"{u.cache_read_tokens:,} ({u.cache_hit_rate:.0%} hit) · main ${u.cost_usd:.4f}"
            f" · subagents ${sub:.4f} · cap ${agent.loop.limits.max_cost_usd:.2f}")
    elif cmd == "context":
        ce = agent.loop.context
        if rest == "compact":
            await ce.compact(agent.loop)
            say(f"compacted to {len(agent.loop.history)} messages")
        else:
            n = await ce.count(agent.loop.system_prompt(), agent.loop.history,
                               agent.loop.runtime.registry.schemas())
            say(f"{n:,} / {ce.window:,} tokens ({100 * n / ce.window:.1f}%) · compacts at "
                f"{ce.threshold:.0%} · {ce.compactions} compaction(s) so far")
    elif cmd == "rewind":
        turns = agent.recorder.turns()
        if not rest:
            if not turns:
                say("nothing to rewind yet")
            for t in turns:
                i = agent.recorder.turn_history_len[t]
                msg = agent.loop.history[i].content if i < len(agent.loop.history) else ""
                say(f"  {t}: {msg[:80]}")
            say("use /rewind N to go back to just before turn N")
        else:
            try:
                restored = agent.rewind(int(rest))
                say(f"[green]rewound to before turn {rest}; restored {len(restored)} file(s)[/green]"
                    + ("".join(f"\n  {r}" for r in restored)))
            except ValueError as e:
                say(f"[red]{e}[/red]")
    elif cmd == "remember":
        scope = "project"
        for flag, sc in (("--user", "user"), ("--local", "local")):
            if rest.startswith(flag):
                scope, rest = sc, rest[len(flag):].strip()
        try:
            path = agent.remember(rest, scope)
            say(f"[green]saved to {path}[/green]")
        except ValueError as e:
            say(f"[red]{e}[/red]")
    elif cmd == "agents":
        specs = agent.env.factory.specs if agent.env.factory else {}
        for s in specs.values():
            say(f"  {s.name:18} {'writes' if s.writes else 'read-only':9} {s.description}")
        if not specs:
            say("no subagents found in .forge/agents")
    elif cmd == "index":
        say(str(agent.env.index.stats()))
    else:
        say(f"unknown command /{cmd} — try /help")
    return ""


if __name__ == "__main__":
    raise SystemExit(main())
