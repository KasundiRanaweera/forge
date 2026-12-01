"""FR-17 replayable transcript: `forge --replay [SESSION_ID]` re-plays a session from its JSONL log.

The session log (state/session_store.py) holds every message, tool call, tool result, file
change, to-do update, mode change and rewind, in order. Replaying it renders the session the
way it looked live (through the same TUI renderer), or writes it as Markdown
(`--replay ID --output-format text > session.md`), e.g. for a bug report or the viva.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from forge.core.serialize import message_from_dict
from forge.state.session_store import SessionStore

SUMMARY = "<session_summary>"


def transcript_events(root: Path, session_id: str) -> list[dict[str, Any]]:
    """Turn the log records back into the same events the live session emitted."""
    store = SessionStore(root, session_id)
    if not store.path.exists():
        raise FileNotFoundError(f"no session {session_id} in {store.dir}")
    records, torn = SessionStore.read_records(store.path)
    events: list[dict[str, Any]] = []
    for r in records:
        t = r.get("type")
        if t == "meta":
            events.append({"type": "replay_meta", **{k: v for k, v in r.items() if k != "type"}})
        elif t == "message":
            m = message_from_dict(r["m"])
            if m.role == "user":
                kind = "summary" if m.content.startswith(SUMMARY) else "user"
                events.append({"type": kind, "text": m.content})
            elif m.role == "assistant":
                if m.content:
                    events.append({"type": "text", "text": m.content + "\n"})
                for c in m.tool_calls:
                    from forge.tools.runtime import summarize_call
                    events.append({"type": "tool_start", "id": c.id, "name": c.name, "args": c.arguments,
                                   "summary": summarize_call(c.name, c.arguments)})
            elif m.tool_result:
                tr = m.tool_result
                events.append({"type": "tool_end", "id": tr.call_id, "name": "", "ok": tr.ok,
                               "error": tr.error.code if tr.error else None,
                               "preview": (tr.content or (tr.error.message if tr.error else ""))[:300]})
        elif t == "file":
            events.append({"type": "file", "path": r["path"], "via": r.get("via", "tool")})
        elif t == "todos":
            events.append({"type": "todos", "todos": r["todos"]})
        elif t == "mode":
            events.append({"type": "mode", "mode": r["mode"]})
        elif t == "rewind":
            events.append({"type": "rewind", "to_turn": r["to_turn"], "restored": r.get("restored", [])})
        elif t == "replace":
            events.append({"type": "compacted_log", "reason": r.get("reason", "")})
    if torn:
        events.append({"type": "error", "message": f"{torn} half-written line(s) skipped (crash)"})
    return events


def to_markdown(events: list[dict[str, Any]]) -> str:
    out: list[str] = []
    for e in events:
        t = e["type"]
        if t == "replay_meta":
            out.append(f"# FORGE session\n\n- root: `{e.get('root')}`\n- model: `{e.get('model')}`\n- mode: `{e.get('mode')}`\n")
        elif t == "user":
            out.append(f"\n## You\n\n{e['text']}\n")
        elif t == "summary":
            out.append("\n> *(earlier turns were compacted here)*\n")
        elif t == "text":
            out.append(f"\n**FORGE:** {e['text']}")
        elif t == "tool_start":
            out.append(f"- `{e['summary']}`")
        elif t == "tool_end" and not e["ok"]:
            out.append(f"  - ✗ {e['error']}: {e['preview'][:160]}")
        elif t == "file":
            out.append(f"  - changed `{e['path']}`" + (" (via Bash)" if e["via"] == "bash" else ""))
        elif t == "mode":
            out.append(f"\n*mode → {e['mode']}*")
        elif t == "rewind":
            out.append(f"\n*rewound to before turn {e['to_turn']}*")
        elif t == "error":
            out.append(f"\n*{e['message']}*")
    return "\n".join(out) + "\n"


def replay(root: Path, session_id: str, frontend: Any) -> int:
    n = 0
    for e in transcript_events(root, session_id):
        t = e["type"]
        if t == "user":
            frontend.console.print(f"\n[bold]› {e['text']}[/bold]", markup=True, highlight=False)
        elif t == "replay_meta":
            frontend.console.print(f"[dim]replaying session {session_id} · {e.get('model')} · {e.get('mode')}[/dim]")
        elif t == "summary":
            frontend.console.print("[dim](earlier turns were compacted)[/dim]")
        elif t == "file":
            frontend.console.print(f"[dim]  changed {e['path']}[/dim]")
        elif t == "rewind":
            frontend.console.print(f"[magenta]rewound to before turn {e['to_turn']}[/magenta]")
        elif t != "compacted_log":
            frontend.emit(e)
        n += 1
    return n
