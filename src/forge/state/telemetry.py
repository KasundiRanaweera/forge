"""Layer 8 - OpenTelemetry tracing (FR-17): one span per turn, per tool call, per subagent.

    forge.run        a user message (attributes: goal, stop reason, cost)
      forge.turn     one model call (model, input/output/cache tokens, cost)
        forge.tool   one tool call (tool name, ok, error code)
          forge.subagent   a Task-started subagent, with its own turns and tools nested inside

Spans are exported to `.forge/traces/<session>.jsonl` (one JSON span per line, easy to inspect
or load into any OTel tool). If OTEL_EXPORTER_OTLP_ENDPOINT is set and the OTLP exporter package
is installed, spans are also sent there (Jaeger, Honeycomb, Grafana Tempo, ...).

Parent/child links come from OpenTelemetry's context, which follows asyncio tasks, so parallel
tool calls and parallel subagents nest correctly.
"""
from __future__ import annotations

import json
import os
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult

_tracer: trace.Tracer | None = None


class JsonlSpanExporter(SpanExporter):
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        lines = []
        for s in spans:
            ctx = s.get_span_context()
            lines.append(json.dumps({
                "name": s.name, "trace_id": f"{ctx.trace_id:032x}", "span_id": f"{ctx.span_id:016x}",
                "parent_id": f"{s.parent.span_id:016x}" if s.parent else None,
                "start_ns": s.start_time, "end_ns": s.end_time,
                "duration_ms": round(((s.end_time or 0) - (s.start_time or 0)) / 1e6, 3),
                "status": s.status.status_code.name, "attributes": dict(s.attributes or {}),
            }, default=str))
        with self._lock, self.path.open("a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        return None


def setup(root: Path, session_id: str) -> trace.Tracer:
    """Own TracerProvider per FORGE process (not the global one, so tests stay isolated)."""
    global _tracer
    provider = TracerProvider(resource=Resource.create({"service.name": "forge", "forge.session": session_id}))
    provider.add_span_processor(SimpleSpanProcessor(JsonlSpanExporter(root / ".forge" / "traces" / f"{session_id}.jsonl")))
    if os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        try:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
            from opentelemetry.sdk.trace.export import BatchSpanProcessor
            provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
        except ImportError:
            pass  # optional extra; the JSONL file is always written
    _tracer = provider.get_tracer("forge")
    return _tracer


def tracer() -> trace.Tracer:
    return _tracer or trace.get_tracer("forge")  # no-op tracer until setup() is called


@contextmanager
def span(name: str, **attributes: Any) -> Iterator[trace.Span]:
    clean = {f"forge.{k}": v for k, v in attributes.items() if isinstance(v, (str, bool, int, float))}
    with tracer().start_as_current_span(name, attributes=clean) as s:
        yield s


def set_attrs(s: trace.Span, **attributes: Any) -> None:
    for k, v in attributes.items():
        if isinstance(v, (str, bool, int, float)):
            s.set_attribute(f"forge.{k}", v)


def read_spans(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()] if path.exists() else []
