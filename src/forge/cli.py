"""`forge` entry point: interactive REPL, or headless with -p."""
from __future__ import annotations

import argparse
import asyncio
import signal
import sys
from pathlib import Path

from forge import __version__
from forge.core.types import Limits, PermissionMode
from forge.interface.interface import ExitCode
from forge.llm.interface import ProviderError

HELP = """Commands:
  /mode <ask|accept-edits|plan>   change permission mode
  /plan                           switch to plan mode (read-only until you approve a plan)
  /todos                          show the to-do list
  /cost                           tokens, cache hit rate and cost so far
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
        import os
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
    agent = build_agent(find_root(Path.cwd()), fe, mode, limits, headless=True)
    loop = asyncio.get_running_loop()
    try:
        loop.add_signal_handler(signal.SIGINT, agent.loop.interrupt)
    except (NotImplementedError, RuntimeError):
        pass  # Windows: KeyboardInterrupt is handled in main()
    try:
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
    mode = PermissionMode(args.permission_mode or "ask")
    agent = build_agent(root, fe, mode, limits)
    mode = PermissionMode(args.permission_mode or agent.settings.permission_mode)
    agent.policy.set_mode(mode)
    aio = asyncio.get_running_loop()
    watcher = EscWatcher(lambda: aio.call_soon_threadsafe(agent.loop.interrupt))
    fe.watcher = watcher
    fe.console.print(f"[bold]FORGE {__version__}[/bold] · {root} · mode [magenta]{mode.value}[/magenta]"
                     " · /help for commands, Esc to interrupt")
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
                if handle_slash(text, agent, fe) == "exit":
                    break
                continue
            watcher.start()
            try:
                await agent.loop.run(text)
            finally:
                watcher.stop()
    finally:
        await agent.close()
    return ExitCode.SUCCESS


def handle_slash(text: str, agent, fe) -> str:  # type: ignore[no-untyped-def]
    cmd, _, rest = text[1:].partition(" ")
    if cmd in ("exit", "quit"):
        return "exit"
    if cmd == "help":
        fe.console.print(HELP)
    elif cmd in ("mode", "plan"):
        target = "plan" if cmd == "plan" else rest.strip()
        try:
            agent.policy.set_mode(PermissionMode(target))
            fe.emit({"type": "mode", "mode": target})
        except (ValueError, PermissionError) as e:
            fe.console.print(f"[red]{e}[/red]")
    elif cmd == "todos":
        fe.render_todos(agent.session.todos)
    elif cmd == "cost":
        u = agent.loop.usage
        fe.console.print(f"input {u.input_tokens:,} · output {u.output_tokens:,} · cache read "
                         f"{u.cache_read_tokens:,} ({u.cache_hit_rate:.0%} hit) · ${u.cost_usd:.4f}")
    else:
        fe.console.print(f"unknown command /{cmd} — try /help")
    return ""


if __name__ == "__main__":
    raise SystemExit(main())
