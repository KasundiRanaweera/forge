"""`forge` entry point: interactive REPL, or headless with -p.

    forge                              interactive session
    forge "goal"                       interactive, starting with a goal
    forge -p "goal" --output-format stream-json      headless / CI (FR-14)
    forge --workflow "goal"            fixed CrewAI pipeline: explore→plan→implement→verify→review
    forge --resume [SESSION_ID]        continue a session, even after kill -9 (FR-10)
    forge -p "goal" --git-branch --git-commit --draft-pr      CI: branch, commit, draft PR (FR-14)
    forge --mcp-server                 expose FORGE's tools to other apps over MCP stdio (FR-12)
    forge --sandbox container          run all commands in a locked-down container (ADR-008)
    forge --dashboard [PORT]           live web dashboard on http://127.0.0.1:8737 (FR-17)
    forge --replay [SESSION_ID]        replay a session transcript (Markdown with --output-format text)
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
  /verify                         run the build/lint/type-check/test checks now
  /commit [message]               commit the current changes (never pushes)
  /index                          code index status
  /<custom> [args]                your own commands from .forge/commands/*.md ($ARGUMENTS)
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
    p.add_argument("--mcp-server", action="store_true", help="Expose FORGE tools as an MCP server (stdio)")
    p.add_argument("--sandbox", choices=["host", "container"], default=None,
                   help="Where shell commands run (default from settings; container needs Docker/Podman)")
    p.add_argument("--dashboard", nargs="?", const=8737, type=int, metavar="PORT",
                   help="Serve a live dashboard (agent tree, tokens, cost) on 127.0.0.1 (FR-17)")
    p.add_argument("--replay", nargs="?", const="latest", metavar="SESSION_ID",
                   help="Replay a session transcript; with --output-format text, print it as Markdown")
    p.add_argument("--approve-plan", action="store_true",
                   help="Headless: approve the plan automatically. Without it, a headless run started in "
                        "plan mode stays read-only and returns the plan")
    p.add_argument("--git-branch", action="store_true", help="Headless: work on a new forge/<goal> branch")
    p.add_argument("--git-commit", action="store_true", help="Headless: commit the result if it succeeded")
    p.add_argument("--draft-pr", action="store_true",
                   help="Headless: push the forge/* branch (never force) and open a draft PR with gh")
    p.add_argument("--version", action="version", version=f"forge {__version__}")
    return p


def utf8_streams() -> None:
    """Piped output on Windows defaults to cp1252, so a tool output with '✔' crashed headless runs."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def main(argv: list[str] | None = None) -> int:
    utf8_streams()
    args = build_parser().parse_args(argv)
    from forge.core.dotenv import load_dotenv
    load_dotenv(Path.cwd() / ".env")  # API keys only; a key set in the shell wins
    if args.permission_mode == PermissionMode.BYPASS.value:
        from forge.sandbox.detect import running_in_container
        if not running_in_container():
            print("forge: bypass mode is refused outside a container (FR-04)", file=sys.stderr)
            return ExitCode.USAGE_ERROR
    if args.model:
        os.environ["FORGE_MODEL"] = args.model
    limits = Limits(max_turns=args.max_turns, max_cost_usd=args.max_cost)
    try:
        if args.replay:
            return run_replay(args)
        if args.mcp_server:
            return asyncio.run(run_mcp_server(args, limits))
        if args.headless_goal:
            return asyncio.run(run_headless(args, limits))
        return asyncio.run(run_interactive(args, limits))
    except ProviderError as e:
        print(f"forge: {e}", file=sys.stderr)
        return ExitCode.USAGE_ERROR
    except KeyboardInterrupt:
        return ExitCode.INTERRUPTED


def run_replay(args: argparse.Namespace) -> int:
    from forge.interface.replay import replay, to_markdown, transcript_events
    from forge.orchestrator.app import find_root
    from forge.state.session_store import SessionStore
    root = find_root(Path.cwd())
    sid = SessionStore.latest(root) if args.replay == "latest" else args.replay
    if not sid:
        print("forge: no sessions to replay", file=sys.stderr)
        return ExitCode.USAGE_ERROR
    try:
        if args.output_format == "text" and not sys.stdout.isatty():
            sys.stdout.write(to_markdown(transcript_events(root, sid)))
        else:
            from forge.interface.tui import TuiFrontend
            replay(root, sid, TuiFrontend())
    except FileNotFoundError as e:
        print(f"forge: {e}", file=sys.stderr)
        return ExitCode.USAGE_ERROR
    return ExitCode.SUCCESS


async def attach_dashboard(args: argparse.Namespace, fe: Any, limits: Limits) -> tuple[Any, Any]:
    """Wrap the frontend so every event also reaches the dashboard (FR-17)."""
    if args.dashboard is None:  # (0 is valid: "any free port")
        return fe, None
    from forge.interface.dashboard import DashboardFrontend, DashboardHub
    hub = DashboardHub(budget_usd=limits.max_cost_usd)
    port = await hub.start(args.dashboard)
    print(f"forge: dashboard on http://127.0.0.1:{port}", file=sys.stderr)
    return DashboardFrontend(fe, hub), hub


async def run_mcp_server(args: argparse.Namespace, limits: Limits) -> int:
    """stdout is the MCP channel, so nothing else may be printed there."""
    from forge.interface.headless import HeadlessFrontend
    from forge.interface.mcp_server import serve_stdio
    from forge.orchestrator.app import build_agent, find_root
    fe = HeadlessFrontend("text", out=sys.stderr, err=sys.stderr, auto_approve_plan=False)
    agent = build_agent(find_root(Path.cwd()), fe, PermissionMode(args.permission_mode or "plan"),
                        limits, headless=True, sandbox_mode=args.sandbox)
    try:
        await agent.start()
        await serve_stdio(agent)
    finally:
        await agent.close()
    return ExitCode.SUCCESS


async def run_headless(args: argparse.Namespace, limits: Limits) -> int:
    from forge.interface.gitops import GitOps, GitOpsError
    from forge.interface.headless import HeadlessFrontend
    from forge.orchestrator.app import build_agent, find_root
    mode = PermissionMode(args.permission_mode or "accept-edits")
    # Nobody is there to approve a plan. Auto-approving would turn a read-only plan-mode run (e.g. a
    # PR review) into write access whenever an injected instruction makes the model call ExitPlanMode.
    approve = args.approve_plan or mode != PermissionMode.PLAN
    fe, hub = await attach_dashboard(args, HeadlessFrontend(args.output_format, auto_approve_plan=approve, plan_only=not approve), limits)
    root = find_root(Path.cwd())
    git = GitOps(root)
    branch = ""
    if args.git_branch or args.draft_pr:
        try:
            branch = git.create_branch(args.headless_goal)
            fe.emit({"type": "git", "action": "branch", "branch": branch})
        except GitOpsError as e:
            print(f"forge: {e}", file=sys.stderr)
            return ExitCode.USAGE_ERROR
    agent = build_agent(root, fe, mode, limits, headless=True, resume=args.resume, sandbox_mode=args.sandbox)
    if hub:
        hub.state["session"] = agent.recorder.session_id
    for note in agent.resume_notes:
        fe.emit({"type": "resume", "note": note})
    loop = asyncio.get_running_loop()
    try:
        loop.add_signal_handler(signal.SIGINT, agent.loop.interrupt)
    except (NotImplementedError, RuntimeError):
        pass  # Windows: KeyboardInterrupt is handled in main()
    from forge.context.extensions import expand_slash
    goal = expand_slash(args.headless_goal, agent.env.commands) or args.headless_goal  # FR-16
    try:
        await agent.start()
        if args.workflow:
            from forge.orchestrator.flow import run_workflow
            result = await run_workflow(agent, goal)
        else:
            result = await agent.loop.run(goal)
    finally:
        await agent.close()
        if hub:
            await hub.close()
    if result.success and (args.git_commit or args.draft_pr):
        try:
            sha = git.commit(f"forge: {args.headless_goal}", result.summary[:3000])
            fe.emit({"type": "git", "action": "commit", "sha": sha})
            if args.draft_pr and sha:
                git.push(branch)
                url = git.draft_pr(branch, f"FORGE: {args.headless_goal}", result.summary)
                fe.emit({"type": "git", "action": "draft_pr", "url": url})
        except GitOpsError as e:
            fe.emit({"type": "error", "message": str(e)})
    return int(fe.finish(result))


async def run_interactive(args: argparse.Namespace, limits: Limits) -> int:
    from prompt_toolkit import PromptSession
    from prompt_toolkit.patch_stdout import patch_stdout

    from forge.interface.keys import EscWatcher
    from forge.interface.tui import TuiFrontend
    from forge.orchestrator.app import build_agent, find_root

    tui = TuiFrontend()
    fe, hub = await attach_dashboard(args, tui, limits)
    root = find_root(Path.cwd())
    agent = build_agent(root, fe, PermissionMode(args.permission_mode or "ask"), limits,
                        resume=args.resume, sandbox_mode=args.sandbox)
    if hub:
        hub.state["session"] = agent.recorder.session_id
    await agent.start()
    mode = PermissionMode(args.permission_mode or agent.settings.permission_mode)
    try:
        agent.policy.set_mode(mode)
    except PermissionError as e:
        fe.console.print(f"[red]{e}; using ask mode[/red]")
    aio = asyncio.get_running_loop()
    watcher = EscWatcher(lambda: aio.call_soon_threadsafe(agent.loop.interrupt))
    tui.watcher = watcher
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
                from forge.context.extensions import expand_slash
                custom = expand_slash(text, agent.env.commands)
                if custom is None:
                    if await handle_slash(text, agent, fe) == "exit":
                        break
                    continue
                fe.console.print(f"[dim]running /{text[1:].split(' ')[0]}[/dim]")
                text = custom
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
        if hub:
            await hub.close()
    return ExitCode.SUCCESS


async def handle_slash(text: str, agent: Any, fe: Any) -> str:
    cmd, _, rest = text[1:].partition(" ")
    rest = rest.strip()
    say = fe.console.print
    if cmd in ("exit", "quit"):
        return "exit"
    if cmd == "help":
        say(HELP)
        env = getattr(agent, "env", None)
        for c in (env.commands.values() if env else []):
            say(f"  /{c.name} {c.argument_hint}".ljust(34) + c.description)
        if env and env.skills:
            say("Skills (loaded on demand): " + ", ".join(sorted(env.skills)))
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
        for model, c in getattr(agent.loop, "cost_by_model", {}).items():
            say(f"  {model}: ${c:.4f}")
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
    elif cmd == "verify":
        v = agent.loop.verifier
        if not v or not v.commands:
            say("no verification commands found; add \"verify\": {\"commands\": [...]} to settings")
        else:
            report = await v.run(agent.loop.runtime)
            say(report.markdown(), markup=False)
    elif cmd == "commit":
        from forge.interface.gitops import GitOps, GitOpsError
        try:
            sha = GitOps(agent.env.root).commit(rest or "forge: work in progress")
            say(f"committed {sha[:8]}" if sha else "nothing to commit")
        except GitOpsError as e:
            say(f"[red]{e}[/red]")
    else:
        say(f"unknown command /{cmd} — try /help")
    return ""


if __name__ == "__main__":
    raise SystemExit(main())
