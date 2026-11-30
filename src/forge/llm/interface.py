"""Provider adapters + model router (FR-15). Used by Layer 2; kept separate so each provider
can be swapped, or replaced by a recorded cassette in tests, without touching the loop."""
from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Protocol

from forge.core.types import Message, ToolCall, Usage


@dataclass
class StreamEvent:
    kind: str  # "text" | "tool_call" | "done"
    text: str = ""
    tool_call: ToolCall | None = None
    usage: Usage = field(default_factory=Usage)
    stop_reason: str = ""
    model: str = ""  # which model actually answered (set by the router; matters after failover)


class ProviderError(Exception):
    def __init__(self, message: str, status: int | None = None, retryable: bool = False,
                 retry_after: float | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.retryable = retryable
        self.retry_after = retry_after


class Provider(Protocol):
    name: str

    def stream(self, model: str, system: str, messages: list[Message],
               tools: list[dict[str, Any]], max_tokens: int) -> AsyncIterator[StreamEvent]: ...

    async def count_tokens(self, model: str, system: str, messages: list[Message],
                           tools: list[dict[str, Any]]) -> int: ...


class ModelRouter(Protocol):
    def model_for(self, role: str) -> tuple[Provider, str]:
        """role = orchestrator | explorer | implementer | ... -> (provider, model id)."""

    def stream_with_failover(self, role: str, system: str, messages: list[Message],
                             tools: list[dict[str, Any]]) -> AsyncIterator[StreamEvent]:
        """Retry 429/5xx with jittered exponential backoff, then fail over to next provider."""
