"""Record / replay LLM traffic ("cassettes") so tests run offline and deterministically (NFR-Quality).

    FORGE_CASSETTE=tests/cassettes/bugfix.jsonl FORGE_CASSETTE_MODE=record  forge -p "..."   # real model, saved
    FORGE_CASSETTE=tests/cassettes/bugfix.jsonl FORGE_CASSETTE_MODE=replay  forge -p "..."   # no network

A cassette is JSONL: one `meta` line, then one line per model call with the request
fingerprint and every streamed event (text, tool calls, usage, stop reason, model).

Replay returns the recorded calls in order. Each call's request fingerprint is compared with
the recorded one. The fingerprint ignores things that legitimately differ between machines
(the workspace path, OS version, tool-call ids), so a mismatch means FORGE itself now behaves
differently, which is exactly what a regression test should catch. `strict=True` turns a
mismatch into an error; otherwise it is reported as a warning.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from forge.core.serialize import message_to_dict
from forge.core.types import Message, ToolCall, Usage
from forge.llm.interface import ProviderError, StreamEvent

_ENV_SECTION = re.compile(r"# Environment\n(?:- .*\n)+")


class CassetteMismatch(ProviderError):
    pass


def fingerprint(system: str, messages: list[Message], tools: list[dict[str, Any]], root: str = "") -> str:
    """Stable hash of what FORGE asked: roles, text, tool names/arguments, tool result codes."""
    def norm(text: str) -> str:
        text = _ENV_SECTION.sub("", text)
        return text.replace(root, "<ROOT>").replace(root.replace("\\", "/"), "<ROOT>") if root else text

    parts = [norm(system), ",".join(t["name"] for t in tools)]
    for m in messages:
        d = message_to_dict(m)
        parts.append(m.role + ":" + norm(d.get("content", "")))
        for c in d.get("tool_calls", []):
            parts.append(f"call {c['name']} {norm(json.dumps(c['arguments'], sort_keys=True))}")
        r = d.get("tool_result")
        if r:
            parts.append(f"result ok={r['ok']} err={(r.get('error') or {}).get('code')}")
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:16]


def _event_to_dict(e: StreamEvent) -> dict[str, Any]:
    d: dict[str, Any] = {"kind": e.kind}
    if e.text:
        d["text"] = e.text
    if e.tool_call:
        d["tool_call"] = {"id": e.tool_call.id, "name": e.tool_call.name, "arguments": e.tool_call.arguments}
    if e.kind == "done":
        u = e.usage
        d.update(usage=[u.input_tokens, u.output_tokens, u.cache_read_tokens, u.cache_write_tokens],
                 stop_reason=e.stop_reason, model=e.model)
    return d


def _event_from_dict(d: dict[str, Any]) -> StreamEvent:
    tc = d.get("tool_call")
    u = d.get("usage", [0, 0, 0, 0])
    return StreamEvent(d["kind"], text=d.get("text", ""),
                       tool_call=ToolCall(tc["id"], tc["name"], tc["arguments"]) if tc else None,
                       usage=Usage(u[0], u[1], u[2], u[3]), stop_reason=d.get("stop_reason", ""),
                       model=d.get("model", ""))


class RecordingProvider:
    """Wraps a real provider and appends every call to the cassette."""

    def __init__(self, inner: Any, path: Path, root: str = "", synthetic: bool = False) -> None:
        self.inner = inner
        self.name = getattr(inner, "name", "recorded")
        self.path = Path(path)
        self.root = root
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"type": "meta", "recorded_at": time.strftime("%Y-%m-%d %H:%M"),
                                         "provider": self.name, "synthetic": synthetic}) + "\n",
                             encoding="utf-8")
        self.seq = 0

    def _append(self, record: dict[str, Any]) -> None:
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")

    async def stream(self, model: str, system: str, messages: list[Message],
                     tools: list[dict[str, Any]], max_tokens: int = 8192) -> AsyncIterator[StreamEvent]:
        events = []
        async for ev in self.inner.stream(model, system, messages, tools, max_tokens):
            events.append(_event_to_dict(ev))
            yield ev
        self.seq += 1
        self._append({"type": "call", "seq": self.seq, "model": model,
                      "request": fingerprint(system, messages, tools, self.root), "events": events})

    async def count_tokens(self, model: str, system: str, messages: list[Message],
                           tools: list[dict[str, Any]]) -> int:
        n = await self.inner.count_tokens(model, system, messages, tools)
        self._append({"type": "count", "value": n})
        return int(n)


class ReplayProvider:
    """Plays a cassette back. No network, no key, same result every time."""
    name = "replay"

    def __init__(self, path: Path, root: str = "", strict: bool = False) -> None:
        lines = [json.loads(x) for x in Path(path).read_text(encoding="utf-8").splitlines() if x.strip()]
        self.meta = lines[0] if lines and lines[0].get("type") == "meta" else {}
        self.calls = [r for r in lines if r.get("type") == "call"]
        self.counts = [r["value"] for r in lines if r.get("type") == "count"]
        self.root = root
        self.strict = strict
        self.mismatches: list[int] = []
        self._i = 0

    async def stream(self, model: str, system: str, messages: list[Message],
                     tools: list[dict[str, Any]], max_tokens: int = 8192) -> AsyncIterator[StreamEvent]:
        if self._i >= len(self.calls):
            raise CassetteMismatch(f"cassette exhausted after {len(self.calls)} calls: FORGE made an extra model call")
        rec = self.calls[self._i]
        self._i += 1
        if rec["request"] != fingerprint(system, messages, tools, self.root):
            self.mismatches.append(rec["seq"])
            if self.strict:
                raise CassetteMismatch(f"call {rec['seq']}: FORGE sent a different request than when recorded")
        for d in rec["events"]:
            yield _event_from_dict(d)

    async def count_tokens(self, model: str, system: str, messages: list[Message],
                           tools: list[dict[str, Any]]) -> int:
        if self.counts:
            return int(self.counts.pop(0))
        from forge.context.engine import estimate_tokens
        return estimate_tokens(system, messages, tools)

    @property
    def exhausted(self) -> bool:
        return self._i >= len(self.calls)
