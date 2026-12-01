"""USD per million tokens: (input, output, cache_read, cache_write).

List prices, checked 1 Dec 2026 against openai.com/api/pricing and groq.com/pricing.
OpenAI and Groq cache automatically (no write charge); Groq gives 50% off cached input.
An unknown model is charged at the most expensive known rate, so the hard budget cap
can only stop a run early, never let it overspend.
"""
from __future__ import annotations

from forge.core.types import Usage

PRICES: dict[str, tuple[float, float, float, float]] = {
    "claude-sonnet-4-5": (3.00, 15.00, 0.30, 3.75),
    "claude-sonnet-4": (3.00, 15.00, 0.30, 3.75),
    "claude-haiku-4-5": (1.00, 5.00, 0.10, 1.25),
    "claude-opus-4-1": (15.00, 75.00, 1.50, 18.75),
    "gpt-4.1": (2.00, 8.00, 0.50, 0.0),
    "gpt-4.1-mini": (0.40, 1.60, 0.10, 0.0),
    "gpt-4o": (2.50, 10.00, 1.25, 0.0),
    "gpt-4o-mini": (0.15, 0.60, 0.075, 0.0),
    "gpt-5-mini": (0.25, 2.00, 0.025, 0.0),
    "gpt-5-nano": (0.05, 0.40, 0.005, 0.0),
    "gpt-5": (1.25, 10.00, 0.125, 0.0),
    "openai/gpt-oss-120b": (0.15, 0.60, 0.075, 0.0),  # Groq
    "openai/gpt-oss-20b": (0.075, 0.30, 0.0375, 0.0),  # Groq
    "moonshotai/kimi-k2-instruct-0905": (1.00, 3.00, 0.50, 0.0),  # Groq
}
FALLBACK = max(PRICES.values(), key=lambda p: p[1])
LOCAL_MODELS: set[str] = set()  # models served by Ollama on this machine: no per-token price


def register_local(model: str) -> None:
    LOCAL_MODELS.add(model)


def price_for(model: str) -> tuple[float, float, float, float]:
    if model in LOCAL_MODELS:
        return (0.0, 0.0, 0.0, 0.0)
    # longest matching prefix, so "claude-sonnet-4-5-20250929" finds "claude-sonnet-4-5"
    best = max((k for k in PRICES if model.startswith(k)), key=len, default=None)
    return PRICES[best] if best else FALLBACK


def cost(model: str, u: Usage) -> float:
    pin, pout, pread, pwrite = price_for(model)
    return (u.input_tokens * pin + u.output_tokens * pout
            + u.cache_read_tokens * pread + u.cache_write_tokens * pwrite) / 1_000_000
