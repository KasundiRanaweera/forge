"""Secret redaction before ANY text leaves for an LLM provider (NFR-Security, threat I1).

Two layers:
  1. Known secret *formats* (AWS, GitHub, OpenAI, Anthropic, Slack, Google, Stripe, private
     key blocks, JWTs, `password = "..."` style assignments, URLs with passwords).
  2. Exact *values* of environment variables whose names look secret (…KEY, …TOKEN, …SECRET,
     …PASSWORD …): if such a value appears anywhere in a prompt, it is replaced.

Regex is fine here (unlike shell policy) because a false positive only hides some text from the
model; it can never grant a permission.
"""
from __future__ import annotations

import os
import re
from dataclasses import replace

from forge.core.types import Message, ToolResult

PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("PRIVATE_KEY", re.compile(r"-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----[\s\S]+?-----END (?:[A-Z ]+ )?PRIVATE KEY-----")),
    ("AWS_ACCESS_KEY", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("AWS_SECRET", re.compile(r"(?i)aws_secret_access_key\s*[=:]\s*['\"]?[A-Za-z0-9/+=]{40}")),
    ("GITHUB_TOKEN", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{60,})\b")),
    ("ANTHROPIC_KEY", re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{20,}")),
    ("OPENAI_KEY", re.compile(r"\bsk-(?:proj-|svcacct-)?[A-Za-z0-9_\-]{20,}")),
    ("GROQ_KEY", re.compile(r"\bgsk_[A-Za-z0-9]{20,}")),
    ("SLACK_TOKEN", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}")),
    ("GOOGLE_API_KEY", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("STRIPE_KEY", re.compile(r"\b(?:sk|rk)_(?:live|test)_[0-9A-Za-z]{20,}\b")),
    ("JWT", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")),
    ("URL_PASSWORD", re.compile(r"(?<=://)[^/\s:@]+:[^/\s@]{3,}(?=@)")),
    ("ASSIGNED_SECRET", re.compile(
        r"(?i)(?<![A-Za-z0-9])((?:password|passwd|pwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token|"
        r"client[_-]?secret)\s*[=:]\s*)(['\"]?)([^\s'\"]{8,})\2")),
]
SECRET_ENV = re.compile(r"(?i)(key|token|secret|passw|credential|private)")
MIN_ENV_LEN = 8


def _env_secrets() -> list[str]:
    vals = {v for k, v in os.environ.items() if SECRET_ENV.search(k) and len(v) >= MIN_ENV_LEN}
    return sorted(vals, key=len, reverse=True)


def redact(text: str, extra_values: list[str] | None = None) -> tuple[str, int]:
    """Return (redacted text, number of replacements)."""
    if not text:
        return text, 0
    n = 0
    for value in _env_secrets() + (extra_values or []):
        if value in text:
            n += text.count(value)
            text = text.replace(value, "[REDACTED:ENV]")
    for name, rx in PATTERNS:
        if name == "ASSIGNED_SECRET":
            text, k = rx.subn(lambda m: f"{m.group(1)}{m.group(2)}[REDACTED]{m.group(2)}", text)
        else:
            text, k = rx.subn(f"[REDACTED:{name}]", text)
        n += k
    return text, n


def redact_messages(system: str, messages: list[Message]) -> tuple[str, list[Message], int]:
    """Copies with secrets removed; the original history is never modified."""
    total = 0
    system, k = redact(system)
    total += k
    out = []
    for m in messages:
        content, k = redact(m.content)
        tr, k2 = m.tool_result, 0
        if tr is not None:
            c2, k2 = redact(tr.content)
            if k2:
                tr = ToolResult(tr.call_id, tr.ok, c2, tr.error, tr.truncated, tr.full_output_ref, tr.meta)
        total += k + k2
        # Unchanged messages are passed through as the same object (no copy needed).
        out.append(replace(m, content=content, tool_result=tr) if (k or k2) else m)
    return system, out, total
