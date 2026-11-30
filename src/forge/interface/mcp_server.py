"""Layer 1 - FORGE as an MCP server (FR-12): `forge --mcp-server`.

Other MCP clients (IDEs, other agents) can call FORGE's tools: Read, Grep, Glob, CodeSearch,
Edit, Bash, ... over stdio. Every call goes through FORGE's ToolRuntime, so the permission
engine, stale-write guard, hooks and checkpoints still apply. The server cannot ask a human, so
it runs headless (ASK becomes DENY), in `plan` mode (read-only) unless started with
`--permission-mode accept-edits`.
"""
from __future__ import annotations

import json
import uuid
from typing import Any

from forge.core.types import ToolCall

NOT_EXPOSED = {"Task", "ExitPlanMode", "TodoWrite"}  # need FORGE's own conversation to make sense


def build_server(agent: Any) -> Any:
    import mcp.types as types
    from mcp.server.lowlevel import Server

    server: Any = Server("forge")
    runtime = agent.loop.runtime

    @server.list_tools()
    async def list_tools() -> list[types.Tool]:
        return [types.Tool(name=s["name"], description=s["description"], inputSchema=s["input_schema"])
                for s in runtime.registry.schemas() if s["name"] not in NOT_EXPOSED]

    @server.call_tool()
    async def call_tool(name: str, arguments: dict[str, Any]) -> list[types.TextContent]:
        if name in NOT_EXPOSED:
            raise ValueError(f"{name} is not available over MCP")
        (r,) = await runtime.dispatch([ToolCall(f"mcp-{uuid.uuid4().hex[:8]}", name, arguments or {})])
        if not r.ok:
            # Raising makes the MCP SDK return isError=true with this text.
            raise RuntimeError(json.dumps(r.error.to_dict() if r.error else {"error": "failed"})
                               + (f"\n{r.content}" if r.content else ""))
        return [types.TextContent(type="text", text=r.content)]

    return server


async def serve_stdio(agent: Any) -> None:
    from mcp.server.stdio import stdio_server
    server = build_server(agent)
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())
