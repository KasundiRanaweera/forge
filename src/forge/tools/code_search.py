"""CodeSearch tool (FR-09): ask the code index where a symbol is defined / used, or search
symbols by meaning. Much cheaper for the model than grepping and reading whole files."""
from __future__ import annotations

import re
from typing import Any

from forge.core.types import ToolResult
from forge.tools.interface import Tool, ToolContext

IDENT = re.compile(r"^[A-Za-z_][\w]*(\.[A-Za-z_][\w]*)?$")


class CodeSearchTool(Tool):
    name = "CodeSearch"
    description = (
        "Search the code index (Python, JS, TS, Go). mode='definition': where a symbol is defined; "
        "'references': where it is used; 'semantic': symbols related to a description, e.g. "
        "'parse config file'; 'auto' (default): definition + references for an identifier, "
        "semantic otherwise. Returns path:line lines. Use `Class.method` for methods."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "minLength": 1},
            "mode": {"type": "string", "enum": ["auto", "definition", "references", "semantic"]},
            "limit": {"type": "integer", "minimum": 1, "maximum": 200},
        },
        "required": ["query"],
        "additionalProperties": False,
    }
    read_only = True
    concurrency_safe = True

    def __init__(self, index: Any) -> None:
        self.index = index

    async def run(self, args: dict[str, Any], ctx: ToolContext, call_id: str) -> ToolResult:
        q, mode, limit = args["query"].strip(), args.get("mode", "auto"), args.get("limit", 50)
        if mode == "auto":
            mode = "both" if IDENT.match(q) else "semantic"
        out: list[str] = []
        if mode in ("definition", "both"):
            defs = self.index.where_defined(q)
            out.append(f"Definitions of {q} ({len(defs)}):")
            out += [f"  {h.path}:{h.line}  {h.kind} {h.name}" for h in defs[:limit]] or ["  (none)"]
        if mode in ("references", "both"):
            refs = self.index.where_used(q)
            out.append(f"References to {q.rsplit('.', 1)[-1]} ({len(refs)}):")
            out += [f"  {h.path}:{h.line}" for h in refs[:limit]] or ["  (none)"]
            if len(refs) > limit:
                out.append(f"  [{len(refs) - limit} more; raise limit or narrow with Grep]")
        if mode == "semantic":
            hits = self.index.semantic_search(q, limit)
            out.append(f"Symbols related to '{q}':")
            out += [f"  {h.path}:{h.line}  {h.kind} {h.name}  (score {s:.2f})" for h, s in hits] or ["  (none)"]
        return self.ok(call_id, "\n".join(out))
