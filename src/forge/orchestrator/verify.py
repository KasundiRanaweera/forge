"""Layer 2 - Self-verification (FR-13).

When the model says it is finished AND files changed during this run, FORGE itself runs the
project's build / lint / type-check / test commands. If any fail, the output goes back to the
model ("fix this, then finish") and the loop continues, up to `max_rounds` times. The final
report quotes the commands and their output as evidence.

Commands come from, in order:
  1. settings: "verify": {"commands": ["uv run pytest -q", {"name": "lint", "command": "ruff check ."}]}
  2. detection: pyproject.toml / package.json / go.mod / Cargo.toml / Makefile

They run as ordinary Bash tool calls through the ToolRuntime, so the permission engine, hooks
and checkpoints all apply. A command detected from a repo file (e.g. a package.json script) is
repo content, so it is NOT trusted automatically: if policy denies it, verification reports
"not permitted" instead of running it.
"""
from __future__ import annotations

import json
import re
import tomllib
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from forge.core.types import ToolCall

OUTPUT_TAIL_LINES = 25
VERIFY_TIMEOUT_MS = 600_000
ORDER = {"build": 0, "lint": 1, "typecheck": 2, "test": 3, "custom": 4}


@dataclass
class VerifyCommand:
    name: str
    command: str


@dataclass
class CheckResult:
    name: str
    command: str
    ok: bool
    exit_code: int | None
    tail: str
    error_code: str = ""


@dataclass
class VerifyReport:
    results: list[CheckResult] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return bool(self.results) and all(r.ok for r in self.results)

    @property
    def ran_anything(self) -> bool:
        return any(r.error_code not in ("PERMISSION_DENIED", "USER_DENIED") for r in self.results)

    def evidence(self) -> list[str]:
        return [f"$ {r.command}\n{r.tail}\n[{'PASS' if r.ok else 'FAIL'}: exit {r.exit_code}]"
                for r in self.results]

    def markdown(self) -> str:
        if not self.results:
            return "No verification commands found (add \"verify\": {\"commands\": [...]} to settings)."
        parts = []
        for r in self.results:
            status = "PASS" if r.ok else ("NOT PERMITTED" if r.error_code in ("PERMISSION_DENIED", "USER_DENIED") else "FAIL")
            parts.append(f"**{r.name}: {status}**\n```\n$ {r.command}\n{r.tail}\n```")
        return "\n".join(parts)


def _tail(text: str, n: int = OUTPUT_TAIL_LINES) -> str:
    lines = text.rstrip().splitlines()
    return "\n".join(lines[-n:]) if lines else "(no output)"


def detect_commands(root: Path, settings_raw: dict[str, Any] | None = None) -> list[VerifyCommand]:
    cfg = (settings_raw or {}).get("verify", {})
    if cfg.get("commands"):
        out = []
        for c in cfg["commands"]:
            out.append(VerifyCommand(c.get("name", "custom"), c["command"]) if isinstance(c, dict)
                       else VerifyCommand("custom", str(c)))
        return out
    found: dict[str, str] = {}
    run = "uv run " if (root / "uv.lock").exists() else ""

    pyproject = root / "pyproject.toml"
    if pyproject.exists():
        try:
            data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        except (tomllib.TOMLDecodeError, OSError):
            data = {}
        tool = data.get("tool", {})
        deps = json.dumps(data).lower()
        if "ruff" in tool or '"ruff' in deps:
            found["lint"] = f"{run}ruff check ."
        if "mypy" in tool:
            pkgs = [p.name for p in (root / "src").iterdir() if p.is_dir() and (p / "__init__.py").exists()] \
                if (root / "src").is_dir() else []
            found["typecheck"] = f"{run}mypy " + (" ".join(f"src/{p}" for p in pkgs) or ".")
        if "pytest" in tool or (root / "tests").is_dir() or '"pytest' in deps:
            found["test"] = f"{run}pytest -q"

    pkg = root / "package.json"
    if pkg.exists():
        try:
            scripts = json.loads(pkg.read_text(encoding="utf-8")).get("scripts", {})
        except (json.JSONDecodeError, OSError):
            scripts = {}
        runner = "pnpm" if (root / "pnpm-lock.yaml").exists() else "yarn" if (root / "yarn.lock").exists() else "npm"
        for name, keys in (("build", ["build"]), ("lint", ["lint"]),
                           ("typecheck", ["typecheck", "type-check", "tsc"]), ("test", ["test"])):
            key = next((k for k in keys if k in scripts), None)
            if key and not re.search(r"no test specified", scripts[key]):
                found.setdefault(name, f"{runner} run {key}")

    if (root / "go.mod").exists():
        found.setdefault("build", "go build ./...")
        found.setdefault("lint", "go vet ./...")
        found.setdefault("test", "go test ./...")
    if (root / "Cargo.toml").exists():
        found.setdefault("build", "cargo build --quiet")
        found.setdefault("test", "cargo test --quiet")
    makefile = root / "Makefile"
    if makefile.exists() and not found:
        targets = set(re.findall(r"^([A-Za-z][\w-]*):", makefile.read_text(encoding="utf-8", errors="replace"), re.M))
        for t in ("build", "lint", "test"):
            if t in targets:
                found[t] = f"make {t}"
    return [VerifyCommand(n, c) for n, c in sorted(found.items(), key=lambda kv: ORDER.get(kv[0], 9))]


class Verifier:
    def __init__(self, commands: list[VerifyCommand], max_rounds: int = 3) -> None:
        self.commands = commands
        self.max_rounds = max_rounds

    async def run(self, runtime: Any) -> VerifyReport:
        report = VerifyReport()
        for c in self.commands:
            call = ToolCall(f"verify-{uuid.uuid4().hex[:8]}", "Bash",
                            {"command": c.command, "timeout": VERIFY_TIMEOUT_MS,
                             "description": f"FORGE verification: {c.name}"})
            (r,) = await runtime.dispatch([call])
            exit_code = r.meta.get("exit_code") if r.ok else None
            if r.error and r.error.code == "NONZERO_EXIT":
                m = re.search(r"\[exit code (-?\d+);", r.content)
                exit_code = int(m.group(1)) if m else None
            body = r.content if r.content else (r.error.message if r.error else "")
            body = re.sub(r"\n\[exit code -?\d+; cwd [^\]]*\]$", "", body)
            report.results.append(CheckResult(c.name, c.command, r.ok, 0 if r.ok else exit_code,
                                              _tail(body), r.error.code if r.error else ""))
        return report

    @staticmethod
    def feedback(report: VerifyReport) -> str:
        failed = [r for r in report.results if not r.ok and r.error_code not in ("PERMISSION_DENIED", "USER_DENIED")]
        blocks = "\n\n".join(f"$ {r.command}\n{r.tail}" for r in failed)
        return ("[FORGE automatic verification] These checks FAILED after your changes:\n\n"
                f"{blocks}\n\nFind and fix the cause (do not weaken or delete tests), then finish. "
                "The checks will run again automatically.")
