"""Message <-> plain dict, so history can be written to the session log and read back (FR-10)."""
from __future__ import annotations

from typing import Any

from forge.core.types import Message, ToolCall, ToolError, ToolResult


def message_to_dict(m: Message) -> dict[str, Any]:
    d: dict[str, Any] = {"role": m.role, "content": m.content}
    if m.tool_calls:
        d["tool_calls"] = [{"id": c.id, "name": c.name, "arguments": c.arguments} for c in m.tool_calls]
    if m.tool_result:
        r = m.tool_result
        meta = {k: v for k, v in r.meta.items() if k != "image"}  # images are not logged (size)
        d["tool_result"] = {
            "call_id": r.call_id, "ok": r.ok, "content": r.content, "truncated": r.truncated,
            "full_output_ref": r.full_output_ref, "meta": meta,
            "error": {"code": r.error.code, "message": r.error.message, "hint": r.error.hint}
            if r.error else None,
        }
    return d


def message_from_dict(d: dict[str, Any]) -> Message:
    calls = [ToolCall(c["id"], c["name"], c["arguments"]) for c in d.get("tool_calls", [])]
    result = None
    if d.get("tool_result"):
        r = d["tool_result"]
        err = ToolError(**r["error"]) if r.get("error") else None
        result = ToolResult(r["call_id"], r["ok"], r.get("content", ""), err, r.get("truncated", False),
                            r.get("full_output_ref"), r.get("meta", {}))
    return Message(d["role"], d.get("content", ""), calls, result)
