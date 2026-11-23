"""Provider adapters + model router (FR-15). Used by Layer 2; kept separate so
each provider can be swapped or recorded to a cassette without touching the loop."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Protocol

from forge.core.types import Message, ToolCall, Usage


@dataclass
class StreamEvent:
    kind: str  # "text" | "tool_call" | "done"
    text: str = ""
    tool_call: ToolCall | None = None
    usage: Usage = field(default_factory=Usage)


class Provider(Protocol):
    name: str

    def stream(
        self, model: str, messages: list[Message], tools: list[dict[str, Any]], max_tokens: int
    ) -> AsyncIterator[StreamEvent]: ...

    def count_tokens(self, model: str, messages: list[Message]) -> int: ...

    def price(self, model: str, usage: Usage) -> float: ...


class ModelRouter(Protocol):
    def model_for(self, role: str) -> tuple[Provider, str]:
        """role = orchestrator | explorer | implementer | ... -> (provider, model id)."""

    def stream_with_failover(
        self, role: str, messages: list[Message], tools: list[dict[str, Any]]
    ) -> AsyncIterator[StreamEvent]:
        """Retry 429/5xx with jittered exponential backoff, then fail over to next provider."""
