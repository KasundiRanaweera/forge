"""ScriptedProvider: replays a fixed list of model turns. Used by unit tests and as the base for
recorded cassettes, so tests run offline and give the same result every time."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

from forge.core.types import Message, ToolCall, Usage
from forge.llm.interface import StreamEvent


@dataclass
class Turn:
    text: str = ""
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)  # (tool name, args)
    usage: Usage = field(default_factory=lambda: Usage(input_tokens=100, output_tokens=20))
    delay_s: float = 0.0  # pause mid-stream, to test Esc


class ScriptedProvider:
    name = "scripted"

    def __init__(self, turns: list[Turn]) -> None:
        self.turns = list(turns)
        self.requests: list[list[Message]] = []  # what the loop sent, for assertions
        self._n = 0

    async def stream(self, model: str, system: str, messages: list[Message],
                     tools: list[dict[str, Any]], max_tokens: int = 8192
                     ) -> AsyncIterator[StreamEvent]:
        self.requests.append(list(messages))
        turn = self.turns.pop(0) if self.turns else Turn(text="(script exhausted)")
        half = len(turn.text) // 2
        yield StreamEvent("text", text=turn.text[:half])
        if turn.delay_s:
            await asyncio.sleep(turn.delay_s)
        yield StreamEvent("text", text=turn.text[half:])
        for name, args in turn.calls:
            self._n += 1
            yield StreamEvent("tool_call", tool_call=ToolCall(f"call_{self._n}", name, args))
        yield StreamEvent("done", usage=turn.usage, stop_reason="tool_use" if turn.calls else "end_turn")

    async def count_tokens(self, model: str, system: str, messages: list[Message],
                           tools: list[dict[str, Any]]) -> int:
        from forge.context.engine import estimate_tokens
        return estimate_tokens(system, messages, tools)


class KeyedProvider:
    """Several scripted conversations at once, e.g. one per subagent running in parallel.
    The script is chosen by the first keyword found in the conversation's FIRST message, and
    progress is tracked per conversation (keyed by that first message object)."""
    name = "keyed"

    def __init__(self, scripts: dict[str, list[Turn]], default: list[Turn] | None = None) -> None:
        self.scripts = scripts
        self.default = default or [Turn("(no script)")]
        # id(first message) -> (that message, remaining turns). Holding the message itself keeps
        # it alive, so Python can never reuse its id() for a different conversation.
        self._progress: dict[int, tuple[Message, list[Turn]]] = {}
        self.seen: list[str] = []   # first message of every conversation, for assertions
        self._n = 0

    def _turns_for(self, messages: list[Message]) -> list[Turn]:
        key = id(messages[0])
        if key not in self._progress or self._progress[key][0] is not messages[0]:
            first = messages[0].content
            self.seen.append(first)
            chosen = next((v for k, v in self.scripts.items() if k in first), self.default)
            self._progress[key] = (messages[0], list(chosen))
        return self._progress[key][1]

    async def stream(self, model: str, system: str, messages: list[Message],
                     tools: list[dict[str, Any]], max_tokens: int = 8192
                     ) -> AsyncIterator[StreamEvent]:
        turns = self._turns_for(messages)
        turn = turns.pop(0) if turns else Turn(text="(script exhausted)")
        if turn.delay_s:
            await asyncio.sleep(turn.delay_s)
        yield StreamEvent("text", text=turn.text)
        for name, args in turn.calls:
            self._n += 1
            yield StreamEvent("tool_call", tool_call=ToolCall(f"k{self._n}", name, args))
        yield StreamEvent("done", usage=turn.usage, stop_reason="tool_use" if turn.calls else "end_turn")

    async def count_tokens(self, model: str, system: str, messages: list[Message],
                           tools: list[dict[str, Any]]) -> int:
        from forge.context.engine import estimate_tokens
        return estimate_tokens(system, messages, tools)
