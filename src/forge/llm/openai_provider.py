"""OpenAI (and OpenAI-compatible) adapter. OpenAI caches matching prompt prefixes
automatically, so keeping the prefix stable (ADR-006) is all that is needed for cache hits."""
from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import AsyncIterator
from typing import Any

from forge.core.types import Message, ToolCall, Usage
from forge.llm.interface import ProviderError, StreamEvent


def to_openai(system: str, messages: list[Message]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = [{"role": "system", "content": system}]
    for m in messages:
        if m.role == "tool" and m.tool_result:
            r = m.tool_result
            text = r.content
            if r.error:
                text = (text + "\n" if text else "") + json.dumps(r.error.to_dict())
            out.append({"role": "tool", "tool_call_id": r.call_id, "content": text or "(empty)"})
            img = r.meta.get("image") if r.meta else None
            if img:  # tool messages can't carry images; attach as a user message
                out.append({"role": "user", "content": [{"type": "image_url", "image_url": {
                    "url": f"data:{img['media_type']};base64,{img['data']}"}}]})
        elif m.role == "assistant":
            msg: dict[str, Any] = {"role": "assistant", "content": m.content or None}
            if m.tool_calls:
                msg["tool_calls"] = [{"id": c.id, "type": "function", "function": {
                    "name": c.name, "arguments": json.dumps(c.arguments)}} for c in m.tool_calls]
            out.append(msg)
        elif m.role == "user":
            out.append({"role": "user", "content": m.content})
    return out


def _tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                              "parameters": t["input_schema"]}} for t in tools]


GROQ_BASE_URL = "https://api.groq.com/openai/v1"


class OpenAIProvider:
    """OpenAI Chat Completions, and any OpenAI-compatible API (Groq) via base_url + key_env."""

    def __init__(self, api_key: str | None = None, base_url: str | None = None,
                 client: Any = None, key_env: str = "OPENAI_API_KEY", name: str = "openai") -> None:
        self.name = name
        if client is None:
            import openai
            key = api_key or os.environ.get(key_env)
            if not key:
                raise ProviderError(f"{key_env} is not set")
            client = openai.AsyncOpenAI(api_key=key, base_url=base_url, max_retries=0)
        self.client = client

    async def stream(self, model: str, system: str, messages: list[Message],
                     tools: list[dict[str, Any]], max_tokens: int = 8192
                     ) -> AsyncIterator[StreamEvent]:
        import openai
        calls: dict[int, dict[str, str]] = {}
        usage = Usage()
        finish = ""
        try:
            extra: dict[str, Any] = {}
            if self.name == "openai":
                # Requests with the same key go to the same cache servers, which raises the
                # prompt-cache hit rate (FR-08). Our prefix (system prompt + tools) is stable per
                # session, so its hash is a good key. Not sent to other OpenAI-compatible APIs.
                extra["prompt_cache_key"] = "forge-" + hashlib.sha256(
                    (system + json.dumps(tools, sort_keys=True)).encode()).hexdigest()[:16]
            resp = await self.client.chat.completions.create(
                model=model, messages=to_openai(system, messages), tools=_tools(tools) or None,
                max_completion_tokens=max_tokens, stream=True, stream_options={"include_usage": True},
                **extra)
            async for chunk in resp:
                if chunk.usage:
                    cached = getattr(getattr(chunk.usage, "prompt_tokens_details", None),
                                     "cached_tokens", 0) or 0
                    usage = Usage(input_tokens=chunk.usage.prompt_tokens - cached,
                                  output_tokens=chunk.usage.completion_tokens,
                                  cache_read_tokens=cached)
                if not chunk.choices:
                    continue
                choice = chunk.choices[0]
                finish = choice.finish_reason or finish
                d = choice.delta
                if d.content:
                    yield StreamEvent("text", text=d.content)
                for tc in d.tool_calls or []:
                    slot = calls.setdefault(tc.index, {"id": "", "name": "", "args": ""})
                    slot["id"] = tc.id or slot["id"]
                    if tc.function:
                        slot["name"] += tc.function.name or ""
                        slot["args"] += tc.function.arguments or ""
        except openai.APIStatusError as e:
            ra = e.response.headers.get("retry-after") if e.response is not None else None
            # 429 "insufficient_quota" (no credits) won't fix itself by waiting: not retryable,
            # so the router fails over to the next provider at once instead of retrying 4x.
            no_credit = "insufficient_quota" in str(e) or "credit_balance" in str(e)
            retryable = not no_credit and (e.status_code in (408, 409, 429) or e.status_code >= 500)
            wait = float(ra) if ra and ra.replace(".", "", 1).isdigit() else None
            if wait is None:  # Groq puts the wait in the message: "Please try again in 8.025s"
                m = re.search(r"try again in ([0-9.]+)s", str(e))
                wait = float(m.group(1)) if m else None
            raise ProviderError(str(e), e.status_code, retryable, wait) from e
        except openai.APIConnectionError as e:
            raise ProviderError(str(e), None, True) from e
        except openai.APIError as e:  # an error sent inside the stream (no HTTP status)
            bad_tool = re.search(r"attempted to call tool '([^']+)'", str(e))
            if bad_tool:
                # Groq checks tool names on its server and aborts the stream when the model invents
                # one (e.g. 'glob' for 'Glob'). Hand it to FORGE as a normal tool call instead, so the
                # runtime answers UNKNOWN_TOOL with the list of real tools and the model corrects itself.
                yield StreamEvent("tool_call", tool_call=ToolCall(
                    f"invalid_{len(calls)}", bad_tool.group(1), {}))
                yield StreamEvent("done", usage=usage, stop_reason="tool_calls")
                return
            raise ProviderError(str(e), None, True) from e
        for i in sorted(calls):
            c = calls[i]
            try:
                args = json.loads(c["args"] or "{}")
            except json.JSONDecodeError:
                args = {"__invalid_json__": c["args"]}  # schema validation reports it to the model
            yield StreamEvent("tool_call", tool_call=ToolCall(c["id"], c["name"], args))
        yield StreamEvent("done", usage=usage, stop_reason=finish)

    async def count_tokens(self, model: str, system: str, messages: list[Message],
                           tools: list[dict[str, Any]]) -> int:
        """tiktoken count plus the documented per-message overhead (3 tokens + 3 for reply).

        tiktoken downloads its vocabulary once (then caches it). If that is impossible (offline
        CI, blocked network) we raise ProviderError and the context engine uses its estimate."""
        import tiktoken
        try:
            try:
                enc = tiktoken.encoding_for_model(model)
            except KeyError:
                enc = tiktoken.get_encoding("o200k_base")
        except Exception as e:  # noqa: BLE001 - network / cache problems
            raise ProviderError(f"tiktoken vocabulary unavailable: {e}") from e
        total = 3
        for m in to_openai(system, messages):
            total += 3
            for v in m.values():
                total += len(enc.encode(v if isinstance(v, str) else json.dumps(v)))
        total += len(enc.encode(json.dumps(_tools(tools)))) if tools else 0
        return total
