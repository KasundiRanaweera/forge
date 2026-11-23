"""Step 1 smoke tests: every layer imports, CLI contract holds, subagents are well-formed."""
from pathlib import Path

import pytest
import yaml

from forge.cli import build_parser, main
from forge.core.types import ToolError, Usage
from forge.interface.interface import ExitCode

ROOT = Path(__file__).resolve().parents[2]
REQUIRED_AGENTS = {"explorer", "architect", "implementer", "tester", "reviewer", "security-auditor"}


@pytest.mark.parametrize("layer", [
    "interface", "orchestrator", "tools", "policy", "context", "memory", "sandbox", "state", "llm",
])
def test_every_layer_has_interface(layer: str) -> None:
    __import__(f"forge.{layer}.interface")


def test_headless_flags_parse() -> None:
    a = build_parser().parse_args(["-p", "fix bug", "--output-format", "stream-json"])
    assert a.headless_goal == "fix bug" and a.output_format == "stream-json"


def test_bypass_refused_outside_container(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("forge.sandbox.detect.running_in_container", lambda: False)
    assert main(["--permission-mode", "bypass", "x"]) == ExitCode.USAGE_ERROR


def test_tool_error_is_structured() -> None:
    e = ToolError("NOT_READ", "file not read", "Call Read on it first").to_dict()
    assert e["error"]["hint"]


def test_cache_hit_rate() -> None:
    u = Usage(input_tokens=40, cache_read_tokens=60)
    assert u.cache_hit_rate == pytest.approx(0.6)


def test_six_subagents_declared() -> None:
    found = {}
    for f in (ROOT / ".forge" / "agents").glob("*.md"):
        _, front, body = f.read_text().split("---", 2)
        meta = yaml.safe_load(front)
        assert {"name", "description", "model", "tools"} <= meta.keys()
        assert body.strip()
        found[meta["name"]] = meta
    assert REQUIRED_AGENTS <= found.keys()
