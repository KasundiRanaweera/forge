"""Layer 6 - Embedding search over code symbols (FR-09, ADR-009).

Default embedder: *feature hashing* of identifier sub-words and character trigrams into a
fixed-size vector. It needs no model download, no network and no API key, is deterministic
(so tests are stable), and is good at "find code about X" when X shares words with names:
  "parse config file"  ->  load_config(), ConfigParser.parse(), read_settings_file()
`Embedder` is a small Protocol, so a provider embedding model can be plugged in later.
"""
from __future__ import annotations

import hashlib
import re
from typing import Protocol

import numpy as np

_SPLIT = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")
STOP = {"the", "a", "an", "of", "to", "in", "and", "or", "for", "is", "where", "what", "how",
        "self", "def", "class", "function", "return", "this", "that", "with"}


def words(text: str) -> list[str]:
    """'parseHTTPResponse_v2' -> ['parse', 'http', 'response', 'v', '2']"""
    out = []
    for token in re.split(r"[^A-Za-z0-9]+", text):
        out += [w.lower() for w in _SPLIT.findall(token)]
    return [w for w in out if w not in STOP]


def _bucket(feature: str, dim: int) -> tuple[int, float]:
    h = hashlib.blake2b(feature.encode(), digest_size=8).digest()  # stable across runs
    n = int.from_bytes(h, "little")
    return n % dim, 1.0 if (n >> 63) & 1 else -1.0


class Embedder(Protocol):
    dim: int

    def embed(self, texts: list[str]) -> np.ndarray: ...


class HashingEmbedder:
    def __init__(self, dim: int = 512) -> None:
        self.dim = dim

    def _features(self, text: str) -> list[tuple[str, float]]:
        feats: list[tuple[str, float]] = []
        for w in words(text):
            feats.append((f"w:{w}", 1.0))
            stem = w[:5]                       # cheap stemming: parse/parser/parsing
            feats.append((f"s:{stem}", 0.7))
            padded = f"^{w}$"
            feats += [(f"t:{padded[i:i + 3]}", 0.3) for i in range(len(padded) - 2)]
        return feats

    def embed(self, texts: list[str]) -> np.ndarray:
        m = np.zeros((len(texts), self.dim), dtype=np.float32)
        cache: dict[str, tuple[int, float]] = {}
        for row, text in enumerate(texts):
            for feat, weight in self._features(text):
                hit = cache.get(feat)
                if hit is None:
                    hit = cache[feat] = _bucket(feat, self.dim)
                m[row, hit[0]] += hit[1] * weight
        norms = np.linalg.norm(m, axis=1, keepdims=True)
        return m / np.where(norms == 0, 1, norms)
