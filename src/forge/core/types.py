"""Shared data types used across all eight layers.

Keeping these in one dependency-free module means every layer can talk to every
other layer through plain dataclasses, and each layer can be tested in isolation.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Literal

Role = Literal["system", "user", "assistant", "tool"]


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class ToolError:
    """Structured error the model can act on (FR-02).

    `code` is machine-readable, `hint` tells the model what to do next.
    """
    code: str
    message: str
    hint: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"error": {"code": self.code, "message": self.message, "hint": self.hint}}


@dataclass
class ToolResult:
    call_id: str
    ok: bool
    content: str = ""
    error: ToolError | None = None
    truncated: bool = False
    full_output_ref: str | None = None  # FR-08: path to full copy when truncated
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class Message:
    role: Role
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_result: ToolResult | None = None
    cache_breakpoint: bool = False  # FR-08: prompt-cache layout marker


class PermissionMode(str, Enum):
    ASK = "ask"
    ACCEPT_EDITS = "accept-edits"
    PLAN = "plan"
    BYPASS = "bypass"


class Decision(str, Enum):
    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float = 0.0

    def add(self, other: "Usage") -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cache_read_tokens += other.cache_read_tokens
        self.cache_write_tokens += other.cache_write_tokens
        self.cost_usd += other.cost_usd

    @property
    def cache_hit_rate(self) -> float:
        total = self.input_tokens + self.cache_read_tokens
        return self.cache_read_tokens / total if total else 0.0


@dataclass
class Limits:
    max_turns: int = 50
    max_tokens: int = 2_000_000
    max_cost_usd: float = 0.60  # NFR: mean <= $0.60 per benchmark task
