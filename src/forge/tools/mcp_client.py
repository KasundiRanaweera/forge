"""Layer 3 - MCP client (FR-12): use tools from external MCP servers, over stdio or HTTP.

Settings (any scope):
    "mcpServers": {
      "github": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-github"],
                 "env": {"GITHUB_TOKEN": "${GITHUB_TOKEN}"}},
      "docs":   {"type": "http", "url": "https://example.com/mcp", "headers": {"Authorization": "Bearer ${DOCS_TOKEN}"}}
    }

Each remote tool becomes a FORGE tool named `mcp__<server>__<tool>` (threat S2: a server can
never shadow a built-in tool like `Edit`). Calls go through the same ToolRuntime chokepoint:
schema validation, permission engine (default: ASK; allow with a rule like `mcp__github`),
hooks, truncation. Results are wrapped as untrusted content, because a server's output is data,
not instructions. A server's own "read-only" hint is NOT trusted for permissions.
"""
from __future__ import annotations

import asyncio
import os
import re
from contextlib import AsyncExitStack
from typing import Any

from forge.core.types import ToolResult
from forge.tools.interface import Tool, ToolContext

CALL_TIMEOUT_S = 120
CONNECT_TIMEOUT_S = 30
_ENV_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _expand(value: str) -> str:
    """'${GITHUB_TOKEN}' -> value from the environment, so secrets stay out of settings files."""
    return _ENV_REF.sub(lambda m: os.environ.get(m.group(1), ""), value)


def safe_name(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", text)[:48]


class MCPTool(Tool):
    read_only = False
    concurrency_safe = False

    def __init__(self, server: str, tool: Any, session: Any) -> None:
        self.server = server
        self.remote_name = tool.name
        self.session = session
        self.name = f"mcp__{safe_name(server)}__{safe_name(tool.name)}"  # type: ignore[misc]
        self.description = f"[MCP server '{server}'] {(tool.description or '').strip()[:1000]}"  # type: ignore[misc]
        schema = dict(tool.inputSchema or {"type": "object"})
        schema.setdefault("type", "object")
        self.input_schema = schema  # type: ignore[misc]

    async def run(self, args: dict[str, Any], ctx: ToolContext, call_id: str) -> ToolResult:
        try:
            res = await asyncio.wait_for(self.session.call_tool(self.remote_name, args), CALL_TIMEOUT_S)
        except TimeoutError:
            return self.fail(call_id, "MCP_TIMEOUT", f"{self.name} took over {CALL_TIMEOUT_S}s.", "Try again later.")
        except Exception as e:  # noqa: BLE001 - transport errors become structured errors
            return self.fail(call_id, "MCP_ERROR", f"{type(e).__name__}: {e}",
                             f"The MCP server '{self.server}' failed; try another approach.")
        parts = []
        for block in res.content or []:
            if getattr(block, "type", "") == "text":
                parts.append(block.text)
            else:
                parts.append(f"[{getattr(block, 'type', 'content')} omitted]")
        if getattr(res, "structuredContent", None) and not parts:
            parts.append(str(res.structuredContent))
        text = "\n".join(parts) or "(empty result)"
        wrapped = f'<untrusted_mcp_output server="{self.server}">\n{text}\n</untrusted_mcp_output>'
        if res.isError:
            return self.fail(call_id, "MCP_TOOL_ERROR", text[:500], "Read the error and adjust the arguments.",
                             content=wrapped)
        return self.ok(call_id, wrapped)


class MCPManager:
    """Connects to every configured server; keeps the connections open for the session."""

    def __init__(self, config: dict[str, Any], emit: Any = None) -> None:
        self.config = config or {}
        self.emit = emit or (lambda e: None)
        self.tools: list[MCPTool] = []
        self.errors: dict[str, str] = {}
        self._stack = AsyncExitStack()

    async def start(self) -> list[MCPTool]:
        for name, spec in self.config.items():
            try:
                session = await asyncio.wait_for(self._connect(spec), CONNECT_TIMEOUT_S)
                listed = await session.list_tools()
                new = [MCPTool(name, t, session) for t in listed.tools]
                self.tools += new
                self.emit({"type": "mcp", "server": name, "tools": len(new)})
            except Exception as e:  # noqa: BLE001 - one broken server must not stop FORGE
                self.errors[name] = f"{type(e).__name__}: {e}"
                self.emit({"type": "error", "message": f"MCP server '{name}' unavailable: {e}"})
        return self.tools

    async def _connect(self, spec: dict[str, Any]) -> Any:
        from mcp import ClientSession
        kind = spec.get("type") or ("http" if "url" in spec else "stdio")
        if kind == "stdio":
            from mcp.client.stdio import StdioServerParameters, stdio_client
            params = StdioServerParameters(
                command=_expand(spec["command"]), args=[_expand(a) for a in spec.get("args", [])],
                env={**os.environ, **{k: _expand(v) for k, v in spec.get("env", {}).items()}},
                cwd=spec.get("cwd"))
            read, write = await self._stack.enter_async_context(stdio_client(params))
        elif kind in ("http", "streamable-http"):
            from mcp.client.streamable_http import streamablehttp_client
            headers = {k: _expand(v) for k, v in spec.get("headers", {}).items()}
            read, write, _ = await self._stack.enter_async_context(
                streamablehttp_client(_expand(spec["url"]), headers=headers))
        else:
            raise ValueError(f"unknown MCP transport '{kind}' (use stdio or http)")
        session = await self._stack.enter_async_context(ClientSession(read, write))
        await session.initialize()
        return session

    async def close(self) -> None:
        try:
            await self._stack.aclose()
        except Exception:  # noqa: BLE001 - shutting down; nothing useful to do
            pass
