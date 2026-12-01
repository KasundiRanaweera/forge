"""Layer 1 - Local live web dashboard (FR-17): `forge --dashboard` -> http://127.0.0.1:8737

Shows, as it happens: the agent tree (main agent + subagents, with status and cost), token use
(input / output / cache hits), total cost against the budget cap, and a log of tool calls.

How it works: `DashboardFrontend` wraps the normal frontend, so every event FORGE emits also
goes to `DashboardHub`. The hub keeps a small state snapshot and streams events to browsers
with Server-Sent Events (`/events`); `/state` returns the snapshot as JSON; `/` serves one
self-contained HTML page (no CDN, works offline). It only listens on 127.0.0.1.
"""
from __future__ import annotations

import asyncio
import json
import time
from collections import deque
from typing import Any

MAX_LOG = 300


class DashboardHub:
    def __init__(self, session_id: str = "", budget_usd: float = 0.0) -> None:
        self.state: dict[str, Any] = {
            "session": session_id, "budget_usd": budget_usd, "started": time.time(),
            "totals": {"cost_usd": 0.0, "input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0,
                       "turns": 0, "tool_calls": 0, "errors": 0},
            "agents": {"main": {"name": "main", "parent": None, "status": "idle", "tools": 0,
                                "cost_usd": 0.0, "last": ""}},
            "todos": [], "mode": "", "log": deque(maxlen=MAX_LOG),
        }
        self._subscribers: set[asyncio.Queue[str]] = set()
        self._sub_cost = 0.0
        self.server: asyncio.base_events.Server | None = None

    # ---- events ----------------------------------------------------------------------------
    def emit(self, e: dict[str, Any]) -> None:
        st, t = self.state, e.get("type")
        agents = st["agents"]
        who = e.get("agent") or "main"
        node = agents.get(e.get("id", "")) if t == "subagent_end" else None
        if t == "subagent_start":
            agents[e["id"]] = {"name": e["agent"], "parent": "main", "status": "running", "tools": 0,
                               "cost_usd": 0.0, "last": e.get("description", "")}
            agents["main"]["status"] = "waiting for subagents"
        elif t == "subagent_end" and node:
            node.update(status="done" if e["success"] else "stopped", cost_usd=e["cost_usd"])
            self._sub_cost += e["cost_usd"]
        elif t == "tool_start":
            st["totals"]["tool_calls"] += 1
            target = self._node_for(who)
            target["tools"] += 1
            target["last"] = e.get("summary", "")
            target["status"] = "running"
        elif t == "tool_end" and not e.get("ok"):
            st["totals"]["errors"] += 1
        elif t == "usage" and who == "main":
            st["totals"].update(input_tokens=e.get("input_tokens", 0), output_tokens=e.get("output_tokens", 0),
                                turns=e.get("turn", 0))
            agents["main"]["cost_usd"] = e.get("cost_usd", 0.0)
            if "cache_hit_rate" in e:
                st["totals"]["cache_hit_rate"] = e["cache_hit_rate"]
        elif t == "text" and who == "main":
            agents["main"]["status"] = "thinking"
        elif t == "todos":
            st["todos"] = e["todos"]
        elif t == "mode":
            st["mode"] = e["mode"]
        elif t == "done" and who == "main":
            agents["main"]["status"] = e.get("stop_reason", "done")
        st["totals"]["cost_usd"] = round(agents["main"]["cost_usd"] + self._sub_cost, 6)
        if t != "text":  # streamed text would flood the log
            st["log"].append({"t": round(time.time() - st["started"], 1), "agent": who, **_brief(e)})
        payload = json.dumps(e, default=str)
        for q in list(self._subscribers):
            if q.qsize() < 1000:
                q.put_nowait(payload)

    def _node_for(self, agent_name: str) -> dict[str, Any]:
        if agent_name == "main":
            return self.state["agents"]["main"]
        running = [n for n in self.state["agents"].values() if n["name"] == agent_name and n["status"] == "running"]
        return running[-1] if running else self.state["agents"]["main"]

    def snapshot(self) -> dict[str, Any]:
        return {**self.state, "log": list(self.state["log"])}

    # ---- HTTP ------------------------------------------------------------------------------
    async def start(self, port: int = 8737) -> int:
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", port)
        return self.server.sockets[0].getsockname()[1]

    async def close(self) -> None:
        if self.server:
            self.server.close()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)
            path = head.split(b" ", 2)[1].decode("latin-1") if b" " in head else "/"
            if path.startswith("/events"):
                await self._sse(writer)
            elif path.startswith("/state"):
                await self._send(writer, 200, "application/json", json.dumps(self.snapshot(), default=str))
            elif path == "/" or path.startswith("/?"):
                await self._send(writer, 200, "text/html; charset=utf-8", PAGE)
            else:
                await self._send(writer, 404, "text/plain", "not found")
        except (TimeoutError, asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            try:
                writer.close()
            except Exception:  # noqa: BLE001
                pass

    @staticmethod
    async def _send(writer: asyncio.StreamWriter, code: int, ctype: str, body: str) -> None:
        data = body.encode()
        writer.write(f"HTTP/1.1 {code} OK\r\nContent-Type: {ctype}\r\nContent-Length: {len(data)}\r\n"
                     "Cache-Control: no-store\r\nConnection: close\r\n\r\n".encode() + data)
        await writer.drain()

    async def _sse(self, writer: asyncio.StreamWriter) -> None:
        q: asyncio.Queue[str] = asyncio.Queue()
        self._subscribers.add(q)
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nCache-Control: no-store\r\n"
                     b"Connection: keep-alive\r\n\r\n")
        try:
            await writer.drain()
            while True:
                try:
                    msg = await asyncio.wait_for(q.get(), 15)
                    writer.write(f"data: {msg}\n\n".encode())
                except TimeoutError:
                    writer.write(b": keep-alive\n\n")
                await writer.drain()
        except (ConnectionError, asyncio.CancelledError):
            pass
        finally:
            self._subscribers.discard(q)


def _brief(e: dict[str, Any]) -> dict[str, Any]:
    t = e.get("type", "")
    text = {"tool_start": e.get("summary", ""), "tool_end": ("ok" if e.get("ok") else f"{e.get('error')}"),
            "subagent_start": f"{e.get('agent')}: {e.get('description', '')}",
            "subagent_end": f"{e.get('agent')} {'done' if e.get('success') else 'stopped'} ${e.get('cost_usd', 0):.4f}",
            "usage": f"${e.get('cost_usd', 0):.4f} total", "error": e.get("message", ""),
            "done": e.get("stop_reason", ""), "mode": e.get("mode", "")}.get(t, "")
    return {"type": t, "text": str(text)[:200]}


class DashboardFrontend:
    """Wraps any frontend: everything it emits also goes to the dashboard."""

    def __init__(self, inner: Any, hub: DashboardHub) -> None:
        self._inner = inner
        self.hub = hub

    def emit(self, e: dict[str, Any]) -> None:
        self._inner.emit(e)
        self.hub.emit(e)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>FORGE dashboard</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
:root{--bg:#0f1115;--panel:#171a21;--line:#262a33;--text:#e6e8eb;--muted:#8b93a1;--accent:#f59e0b;--ok:#22c55e;--bad:#ef4444}
*{box-sizing:border-box}body{margin:0;font:14px/1.45 system-ui,-apple-system,Segoe UI,sans-serif;background:var(--bg);color:var(--text)}
header{display:flex;align-items:baseline;gap:16px;padding:16px 24px;border-bottom:1px solid var(--line)}
header h1{font-size:18px;margin:0;letter-spacing:.5px}header h1 b{color:var(--accent)}#meta{color:var(--muted)}
main{display:grid;grid-template-columns:minmax(280px,1fr) 2fr;gap:16px;padding:16px 24px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:14px 16px}
.card h2{font-size:12px;text-transform:uppercase;letter-spacing:1px;color:var(--muted);margin:0 0 10px}
.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;grid-column:1/-1}
.stat .v{font-size:22px;font-weight:600}.stat .l{color:var(--muted);font-size:12px}
.bar{height:6px;background:var(--line);border-radius:3px;margin-top:6px;overflow:hidden}.bar i{display:block;height:100%;background:var(--accent)}
.node{padding:8px 10px;border-left:2px solid var(--line);margin:6px 0 6px 0}.node.child{margin-left:18px}
.node .n{font-weight:600}.node .s{font-size:12px;color:var(--muted)}.running{border-color:var(--accent)}.done{border-color:var(--ok)}.stopped{border-color:var(--bad)}
#log{max-height:60vh;overflow:auto;font:12px/1.5 ui-monospace,Consolas,monospace}
#log div{display:grid;grid-template-columns:52px 110px 110px 1fr;gap:8px;padding:2px 0;border-bottom:1px solid #1d2129}
.t{color:var(--muted)}.err{color:var(--bad)}.okc{color:var(--ok)}
ul.todos{list-style:none;padding:0;margin:0}ul.todos li{padding:2px 0}.completed{color:var(--muted);text-decoration:line-through}.in_progress{color:var(--accent)}
@media(max-width:800px){main{grid-template-columns:1fr}.stats{grid-template-columns:repeat(2,1fr)}}
</style></head><body>
<header><h1><b>FORGE</b> dashboard</h1><span id="meta">connecting…</span></header>
<main>
<section class="card stats">
 <div class="stat"><div class="v" id="cost">$0.0000</div><div class="l">cost <span id="cap"></span></div><div class="bar"><i id="costbar" style="width:0"></i></div></div>
 <div class="stat"><div class="v" id="tok">0</div><div class="l">input / output tokens</div></div>
 <div class="stat"><div class="v" id="cache">–</div><div class="l">prompt-cache hit rate</div></div>
 <div class="stat"><div class="v" id="tools">0</div><div class="l">tool calls · <span id="errs">0</span> errors</div></div>
</section>
<section class="card"><h2>Agent tree</h2><div id="tree"></div><h2 style="margin-top:16px">To-do</h2><ul class="todos" id="todos"></ul></section>
<section class="card"><h2>Activity</h2><div id="log"></div></section>
</main>
<script>
let S=null;const $=id=>document.getElementById(id);
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
function render(){if(!S)return;const t=S.totals;
 $('meta').textContent=`session ${S.session} · mode ${S.mode||'–'} · turn ${t.turns}`;
 $('cost').textContent='$'+t.cost_usd.toFixed(4);$('cap').textContent=S.budget_usd?`of $${S.budget_usd.toFixed(2)} cap`:'';
 $('costbar').style.width=S.budget_usd?Math.min(100,100*t.cost_usd/S.budget_usd)+'%':'0';
 $('tok').textContent=`${t.input_tokens.toLocaleString()} / ${t.output_tokens.toLocaleString()}`;
 $('cache').textContent=t.cache_hit_rate!=null?Math.round(100*t.cache_hit_rate)+'%':'–';
 $('tools').textContent=t.tool_calls;$('errs').textContent=t.errors;
 const nodes=Object.values(S.agents);$('tree').innerHTML=nodes.map(n=>`<div class="node ${n.parent?'child':''} ${n.status}">
  <div class="n">${esc(n.name)}</div><div class="s">${esc(n.status)} · ${n.tools} tools · $${(n.cost_usd||0).toFixed(4)}</div>
  <div class="s">${esc(n.last)}</div></div>`).join('');
 $('todos').innerHTML=(S.todos||[]).map(x=>`<li class="${x.status}">${x.status==='completed'?'☑':x.status==='in_progress'?'▶':'☐'} ${esc(x.content)}</li>`).join('')||'<li class="t">(none)</li>';
 const log=$('log');log.innerHTML=S.log.slice(-200).map(l=>`<div><span class="t">${l.t}s</span><span>${esc(l.agent)}</span>
  <span class="${l.type==='error'||(l.type==='tool_end'&&l.text!=='ok')?'err':l.type==='tool_end'?'okc':''}">${esc(l.type)}</span><span>${esc(l.text)}</span></div>`).join('');
 log.scrollTop=log.scrollHeight;}
async function refresh(){S=await (await fetch('/state')).json();render();}
refresh();const es=new EventSource('/events');let pending=false;
es.onmessage=()=>{if(!pending){pending=true;setTimeout(()=>{pending=false;refresh();},150);}};
es.onerror=()=>{$('meta').textContent='disconnected (FORGE stopped?)';};
</script></body></html>"""
