"""`forge` entry point. Step 1: argument contract only; wiring comes in Step 2."""
from __future__ import annotations

import argparse
import sys

from forge import __version__
from forge.core.types import PermissionMode
from forge.interface.interface import ExitCode


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="forge", description="Autonomous multi-agent coding CLI")
    p.add_argument("goal", nargs="?", help="Goal in natural language (interactive mode)")
    p.add_argument("-p", "--print", dest="headless_goal", metavar="GOAL",
                   help="Headless/CI mode: run GOAL unattended and exit (FR-14)")
    p.add_argument("--output-format", choices=["text", "json", "stream-json"], default="text")
    p.add_argument("--permission-mode", choices=[m.value for m in PermissionMode], default="ask")
    p.add_argument("--resume", nargs="?", const="latest", metavar="SESSION_ID",
                   help="Resume a session, including one killed with kill -9 (FR-10)")
    p.add_argument("--max-turns", type=int, default=50)
    p.add_argument("--max-cost", type=float, default=0.60, help="Hard budget cap in USD (FR-15)")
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
    # Step 2 wires: Frontend -> AgentLoop -> ToolRegistry/PolicyEngine/...
    print("forge: core loop not implemented yet (Step 2)", file=sys.stderr)
    return ExitCode.SUCCESS


if __name__ == "__main__":
    raise SystemExit(main())
