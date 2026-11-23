"""Layer 3 - Tool Runtime. Typed tool registry, parallel dispatch, cancellation."""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, ClassVar

from forge.core.types import ToolResult


class ToolContext:
    """Everything a tool may touch. Injected so tools are testable in isolation."""

    def __init__(self, cwd: str, session: Any, sandbox: Any, cancel_event: Any) -> None:
        self.cwd = cwd
        self.session = session          # read-tracker for stale-write protection (FR-03)
        self.sandbox = sandbox          # Layer 7 handle
        self.cancel_event = cancel_event  # asyncio.Event set on Esc


class Tool(ABC):
    name: ClassVar[str]
    description: ClassVar[str]
    input_schema: ClassVar[dict[str, Any]]  # JSON Schema (FR-02)
    read_only: ClassVar[bool] = False       # plan mode allows only read_only tools
    concurrency_safe: ClassVar[bool] = False  # may run in parallel within one turn

    @abstractmethod
    async def run(self, args: dict[str, Any], ctx: ToolContext, call_id: str) -> ToolResult: ...

    def permission_key(self, args: dict[str, Any]) -> str:
        """String the policy engine matches rules against, e.g. 'src/app.py'."""
        return ""


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"duplicate tool {tool.name}")
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def schemas(self) -> list[dict[str, Any]]:
        return [
            {"name": t.name, "description": t.description, "input_schema": t.input_schema}
            for t in sorted(self._tools.values(), key=lambda t: t.name)  # stable order -> cache hits
        ]

    def names(self) -> list[str]:
        return sorted(self._tools)
