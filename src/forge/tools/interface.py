"""Layer 3 - Tool Runtime. Typed tool registry, parallel dispatch, cancellation."""
from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

from forge.core.types import ToolError, ToolResult


@dataclass
class ToolContext:
    """Everything a tool may touch. Injected so each tool can be tested on its own."""
    root: Path                      # workspace root; writes outside it are denied
    session: Any                    # orchestrator.session.Session (read tracker, todos, plan)
    shell: Any = None               # sandbox.shell.PersistentShell
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    egress_allowlist: list[str] = field(default_factory=list)

    @property
    def outputs_dir(self) -> Path:
        d = self.root / ".forge" / "outputs"
        d.mkdir(parents=True, exist_ok=True)
        return d


class Tool(ABC):
    name: ClassVar[str]
    description: ClassVar[str]
    input_schema: ClassVar[dict[str, Any]]    # JSON Schema (FR-02)
    read_only: ClassVar[bool] = False         # plan mode allows only read_only tools
    concurrency_safe: ClassVar[bool] = False  # may run in parallel with others in one turn

    @abstractmethod
    async def run(self, args: dict[str, Any], ctx: ToolContext, call_id: str) -> ToolResult: ...

    # helpers so every tool returns the same shape
    @staticmethod
    def ok(call_id: str, content: str, **meta: Any) -> ToolResult:
        return ToolResult(call_id=call_id, ok=True, content=content, meta=meta)

    @staticmethod
    def fail(call_id: str, code: str, message: str, hint: str = "", content: str = "") -> ToolResult:
        return ToolResult(call_id=call_id, ok=False, content=content,
                          error=ToolError(code=code, message=message, hint=hint))


class ToolRegistry:
    def __init__(self, tools: list[Tool] | None = None) -> None:
        self._tools: dict[str, Tool] = {}
        for t in tools or []:
            self.register(t)

    def register(self, tool: Tool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"duplicate tool {tool.name}")
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def subset(self, names: list[str]) -> ToolRegistry:
        """Registry limited to `names` - used to give each subagent only its own tools."""
        return ToolRegistry([t for n, t in self._tools.items() if n in names])

    def schemas(self) -> list[dict[str, Any]]:
        # Sorted by name so the tool block is byte-identical every turn -> prompt-cache hits.
        return [
            {"name": t.name, "description": t.description, "input_schema": t.input_schema}
            for t in sorted(self._tools.values(), key=lambda t: t.name)
        ]

    def names(self) -> list[str]:
        return sorted(self._tools)
