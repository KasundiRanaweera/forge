"""Layer 7 - Allowlist-only egress proxy (NFR-Security, ADR-008).

A small HTTP proxy. The sandbox container sits on a Docker network with NO route to the
internet; its only way out is this proxy, which:
  * for HTTPS, handles `CONNECT host:443` and opens the tunnel only if `host` is allowlisted
    (exact host or a subdomain of an allowlisted domain);
  * for plain HTTP, forwards the request only to allowlisted hosts;
  * refuses IP literals and anything else with 403, and logs every decision.

So even a command FORGE did not anticipate (`python -c "urllib..."`, a malicious postinstall
script) cannot reach a host that is not on the list.

Run standalone (this is what the proxy container runs):
    python -m forge.sandbox.egress_proxy --port 3128 --allow api.anthropic.com pypi.org ...
"""
from __future__ import annotations

import argparse
import asyncio
import ipaddress
import sys
from collections.abc import Callable
from urllib.parse import urlsplit

BUF = 64 * 1024


def host_allowed(host: str, allowlist: list[str]) -> bool:
    host = host.lower().rstrip(".")
    try:
        ipaddress.ip_address(host.strip("[]"))
        return False  # IP literals bypass DNS-based allowlisting: always refuse
    except ValueError:
        pass
    return any(host == a or host.endswith("." + a) for a in (x.lower() for x in allowlist))


class EgressProxy:
    def __init__(self, allowlist: list[str], log: Callable[[str], None] | None = None) -> None:
        self.allowlist = allowlist
        self.log = log or (lambda m: print(m, file=sys.stderr, flush=True))
        self.denied: list[str] = []
        self.allowed: list[str] = []
        self.server: asyncio.base_events.Server | None = None

    async def start(self, host: str = "127.0.0.1", port: int = 0) -> int:
        self.server = await asyncio.start_server(self._handle, host, port)
        return self.server.sockets[0].getsockname()[1]

    async def close(self) -> None:
        if self.server:
            self.server.close()
            await self.server.wait_closed()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 15)
        except (TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            writer.close()
            return
        first = head.split(b"\r\n", 1)[0].decode("latin-1")
        parts = first.split(" ")
        if len(parts) != 3:
            return await self._reply(writer, 400, "bad request")
        method, target, _ = parts
        if method == "CONNECT":
            host, _, port = target.rpartition(":")
            port_n = int(port) if port.isdigit() else 443
        else:
            u = urlsplit(target)
            host, port_n = u.hostname or "", u.port or 80
        host = host.strip("[]")
        if not host_allowed(host, self.allowlist):
            self.denied.append(host)
            self.log(f"egress DENIED {method} {host}:{port_n}")
            return await self._reply(writer, 403, f"{host} is not on the FORGE egress allowlist")
        self.allowed.append(host)
        self.log(f"egress allowed {method} {host}:{port_n}")
        try:
            up_r, up_w = await asyncio.wait_for(asyncio.open_connection(host, port_n), 15)
        except (TimeoutError, OSError) as e:
            return await self._reply(writer, 502, f"cannot reach {host}: {e}")
        if method == "CONNECT":
            writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            await writer.drain()
        else:  # forward the original request (origin-form path) for plain HTTP
            u = urlsplit(target)
            path = (u.path or "/") + (f"?{u.query}" if u.query else "")
            rest = head.split(b"\r\n", 1)[1]
            up_w.write(f"{method} {path} HTTP/1.1\r\n".encode() + rest)
            await up_w.drain()
        await asyncio.gather(self._pipe(reader, up_w), self._pipe(up_r, writer))

    @staticmethod
    async def _pipe(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        try:
            while data := await r.read(BUF):
                w.write(data)
                await w.drain()
        except (ConnectionError, asyncio.CancelledError):
            pass
        finally:
            try:
                w.close()
            except Exception:  # noqa: BLE001
                pass

    @staticmethod
    async def _reply(writer: asyncio.StreamWriter, code: int, msg: str) -> None:
        body = msg.encode()
        writer.write(f"HTTP/1.1 {code} {'Forbidden' if code == 403 else 'Error'}\r\nContent-Type: text/plain\r\n"
                     f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body)
        try:
            await writer.drain()
        finally:
            writer.close()


def main() -> None:
    ap = argparse.ArgumentParser(description="FORGE allowlist egress proxy")
    ap.add_argument("--host", default="0.0.0.0")  # noqa: S104 - inside the proxy container only
    ap.add_argument("--port", type=int, default=3128)
    ap.add_argument("--allow", nargs="*", default=[])
    a = ap.parse_args()

    async def run() -> None:
        p = EgressProxy(a.allow)
        await p.start(a.host, a.port)
        print(f"forge egress proxy on {a.host}:{a.port}, allow={a.allow}", file=sys.stderr, flush=True)
        await asyncio.Event().wait()
    asyncio.run(run())


if __name__ == "__main__":
    main()
