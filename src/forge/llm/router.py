"""FR-15 Model routing: retry with jittered exponential backoff, then fail over (ADR-007).

`RoutedProvider` wraps an ordered chain of (provider, model): the primary first, then the
`models.fallback` entries from settings. For each call:

    try primary up to MAX_ATTEMPTS times on retryable errors (429, 5xx, timeouts),
        waiting min(30, 2^n x random(0.5, 1.5)) s, or the server's Retry-After;
    then try the next entry in the chain, and so on.

A call is only retried if NOTHING has been streamed yet; once text reached the user, a retry
would duplicate it, so the error is raised instead.

After a provider has failed all its retries it is skipped for COOLDOWN_S (a circuit breaker),
so later turns go straight to the backup instead of waiting through the retries again.

It also redacts secrets from every outgoing message (llm/redact.py), so no provider ever sees
a key, whichever entry of the chain is used. The `done` event says which model actually
answered, so cost is charged at the right price after a failover.
"""
from __future__ import annotations

import asyncio
import random
import time
from collections.abc import AsyncIterator, Callable
from typing import Any

from forge.core.types import Message
from forge.llm.interface import Provider, ProviderError, StreamEvent
from forge.llm.redact import redact_messages

MAX_ATTEMPTS = 4
MAX_DELAY_S = 30.0
COOLDOWN_S = 60.0  # after a provider exhausts its retries, skip it for this long (circuit breaker)


def backoff_delay(attempt: int, retry_after: float | None = None, rnd: Callable[[], float] = random.random) -> float:
    if retry_after is not None:
        return min(MAX_DELAY_S, retry_after)
    return min(MAX_DELAY_S, (2 ** attempt) * (0.5 + rnd()))  # jitter 0.5x .. 1.5x, then cap


class RoutedProvider:
    name = "routed"

    def __init__(self, chain: list[tuple[Provider, str]], emit: Callable[[dict[str, Any]], None] | None = None,
                 sleep: Callable[[float], Any] | None = None, redact: bool = True,
                 clock: Callable[[], float] = time.monotonic) -> None:
        if not chain:
            raise ValueError("empty provider chain")
        self.chain = chain
        self.emit = emit or (lambda e: None)
        self.sleep = sleep or (lambda s: asyncio.sleep(s))
        self.redact = redact
        self.redactions = 0
        self.clock = clock
        self.down_until: dict[int, float] = {}  # chain index -> time it may be tried again

    @property
    def primary_model(self) -> str:
        return self.chain[0][1]

    async def stream(self, model: str, system: str, messages: list[Message],
                     tools: list[dict[str, Any]], max_tokens: int = 8192) -> AsyncIterator[StreamEvent]:
        if self.redact:
            system, messages, n = redact_messages(system, messages)
            if n:
                self.redactions += n
                self.emit({"type": "redacted", "count": n})
        last: ProviderError | None = None
        now = self.clock()
        order = [i for i in range(len(self.chain)) if self.down_until.get(i, 0) <= now]
        order = order or list(range(len(self.chain)))  # everything down: try them all again
        for pos, idx in enumerate(order):
            provider, mdl = self.chain[idx]
            for attempt in range(MAX_ATTEMPTS):
                started = False
                try:
                    async for ev in provider.stream(mdl, system, messages, tools, max_tokens):
                        started = True
                        if ev.kind == "done":
                            ev.model = mdl
                        yield ev
                    self.down_until.pop(idx, None)
                    return
                except ProviderError as e:
                    last = e
                    if started:
                        raise  # can't retry transparently once output was shown
                    if not e.retryable:
                        break  # e.g. 400/401: retrying the same provider won't help
                    if attempt < MAX_ATTEMPTS - 1:
                        delay = backoff_delay(attempt, e.retry_after)
                        self.emit({"type": "retry", "provider": provider.name, "model": mdl,
                                   "attempt": attempt + 1, "delay_s": round(delay, 2), "error": str(e)[:200]})
                        await self.sleep(delay)
            self.down_until[idx] = self.clock() + COOLDOWN_S
            if pos + 1 < len(order):
                nxt = self.chain[order[pos + 1]]
                self.emit({"type": "failover", "from": f"{provider.name}:{mdl}",
                           "to": f"{nxt[0].name}:{nxt[1]}", "error": str(last)[:200]})
        raise last or ProviderError("all providers failed")

    async def count_tokens(self, model: str, system: str, messages: list[Message],
                           tools: list[dict[str, Any]]) -> int:
        provider, mdl = self.chain[0]
        return await provider.count_tokens(mdl, system, messages, tools)
