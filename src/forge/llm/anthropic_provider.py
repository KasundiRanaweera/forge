"""Anthropic adapter. Converts FORGE messages to the Messages API, streams text, returns tool
calls, and places prompt-cache breakpoints (ADR-006):
  [tools] [system]  <- breakpoint 1 (stable for the whole session)
  [... history ...] <- breakpoint 2 on the last message, so the next turn reuses everything
"""
from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator
from typing import Any

from forge.core.types import Message, ToolCall, Usage
from forge.llm.interface import ProviderError, StreamEvent

CACHE = {"type": "ephemeral"}


def _tool_result_block(m: Message) -> dict[str, Any]:
    r = m.tool_result
    assert r is not None
    text = r.content
    if r.error:
        text = (text + "\n" if text else "") + json.dumps(r.error.to_dict())
    content: list[dict[str, Any]] = [{"type": "text", "text": text or "(empty)"}]
    img = r.meta.get("image") if r.meta else None
    if img:
        content.append({"type": "image", "source": {"type": "base64", "media_type": img["media_type"],
                                                    "data": img["data"]}})
    return {"type": "tool_result", "tool_use_id": r.call_id, "content": content,
            "is_error": not r.ok}


def to_anthropic(messages: list[Message]) -> list[dict[str, Any]]:
    """Consecutive tool results are grouped into one user turn, as the API requires."""
    out: list[dict[str, Any]] = []
    for m in messages:
        if m.role == "tool":
            block = _tool_result_block(m)
            if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list) \
                    and out[-1]["content"] and out[-1]["content"][0].get("type") == "tool_result":
                out[-1]["content"].append(block)
            else:
                out.append({"role": "user", "content": [block]})
        elif m.role == "assistant":
            blocks: list[dict[str, Any]] = []
            if m.content:
                blocks.append({"type": "text", "text": m.content})
            for c in m.tool_calls:
                blocks.append({"type": "tool_use", "id": c.id, "name": c.name, "input": c.arguments})
            out.append({"role": "assistant", "content": blocks or [{"type": "text", "text": "…"}]})
        elif m.role == "user":
            out.append({"role": "user", "content": [{"type": "text", "text": m.content}]})
    if out:  # rolling cache breakpoint on the newest block
        last = out[-1]["content"][-1]
        last["cache_control"] = CACHE
    return out


def _tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = [dict(t) for t in tools]
    if out:
        out[-1]["cache_control"] = CACHE
    return out


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, api_key: str | None = None, client: Any = None) -> None:
        if client is None:
            import anthropic
            key = api_key or os.environ.get("ANTHROPIC_API_KEY")
            if not key:
                raise ProviderError("ANTHROPIC_API_KEY is not set")
            client = anthropic.AsyncAnthropic(api_key=key, max_retries=0)  # we retry ourselves
        self.client = client

    async def stream(self, model: str, system: str, messages: list[Message],
                     tools: list[dict[str, Any]], max_tokens: int = 8192
                     ) -> AsyncIterator[StreamEvent]:
        import anthropic
        try:
            async with self.client.messages.stream(
                model=model, max_tokens=max_tokens,
                system=[{"type": "text", "text": system, "cache_control": CACHE}],
                messages=to_anthropic(messages), tools=_tools(tools),
            ) as s:
                async for ev in s:
                    if ev.type == "text":
                        yield StreamEvent("text", text=ev.text)
                final = await s.get_final_message()
        except anthropic.APIStatusError as e:
            ra = e.response.headers.get("retry-after") if e.response is not None else None
            raise ProviderError(str(e), e.status_code, e.status_code in (408, 409, 429) or e.status_code >= 500,
                                float(ra) if ra and ra.replace(".", "", 1).isdigit() else None) from e
        except anthropic.APIConnectionError as e:
            raise ProviderError(str(e), None, True) from e
        for block in final.content:
            if block.type == "tool_use":
                yield StreamEvent("tool_call", tool_call=ToolCall(block.id, block.name, dict(block.input)))
        u = final.usage
        yield StreamEvent("done", stop_reason=final.stop_reason or "", usage=Usage(
            input_tokens=u.input_tokens, output_tokens=u.output_tokens,
            cache_read_tokens=getattr(u, "cache_read_input_tokens", 0) or 0,
            cache_write_tokens=getattr(u, "cache_creation_input_tokens", 0) or 0))

    async def count_tokens(self, model: str, system: str, messages: list[Message],
                           tools: list[dict[str, Any]]) -> int:
        r = await self.client.messages.count_tokens(
            model=model, system=system, messages=to_anthropic(messages), tools=tools)
        return int(r.input_tokens)
