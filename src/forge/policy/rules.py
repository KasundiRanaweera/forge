"""Permission rules and settings scopes (FR-04).

Rule syntax:  Tool            -> every call of Tool
              Tool(pattern)   -> Bash(git push:*), Bash(npm test), Edit(src/**), Read(~/.ssh/**),
                                 WebFetch(domain:docs.python.org)

Scopes, lowest to highest: user (~/.forge/settings.json), project (.forge/settings.json),
local (.forge/settings.local.json). Rules from all scopes are combined; for scalar settings
the most specific scope wins. Deny always wins over ask, and ask over allow, whatever scope
each rule came from.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pathspec

from forge.core.types import Decision
from forge.policy.interface import Rule, Scope

EDIT_FAMILY = {"Edit", "Write", "MultiEdit"}
READ_FAMILY = {"Read", "Glob", "Grep", "LS", "CodeSearch"}


def parse_rule(text: str, decision: Decision, scope: Scope) -> Rule:
    text = text.strip()
    if "(" in text and text.endswith(")"):
        tool, pattern = text[: text.index("(")], text[text.index("(") + 1: -1].strip()
        return Rule(decision, tool.strip(), pattern or None, scope)
    return Rule(decision, text, None, scope)


def rule_covers_tool(rule: Rule, tool: str) -> bool:
    """Edit(...) rules also cover Write/MultiEdit; Read(...) rules also cover Glob/Grep/LS."""
    if rule.tool == tool:
        return True
    if rule.tool == "Edit" and tool in EDIT_FAMILY:
        return True
    if rule.tool == "Read" and tool in READ_FAMILY:
        return True
    return rule.tool.startswith("mcp__") and tool.startswith(rule.tool + "__")  # mcp__server


# ---- Bash patterns ------------------------------------------------------------------------
def bash_rule_matches(rule: Rule, argv: list[str]) -> bool:
    """`prefix:*` matches the prefix tokens and anything after; otherwise exact tokens.

    Matching is deliberately asymmetric (conservative either way):
      allow/ask rules: strict token prefix  - `git diff:*` allows `git diff HEAD` only.
      deny rules: same first word, and the other rule words appear in order anywhere after it,
                  so `git push --force:*` also catches `git push origin main --force`.
    """
    if rule.pattern is None:
        return True
    pat = rule.pattern
    wildcard = pat.endswith(":*")
    want = (pat[:-2] if wildcard else pat).split()
    if not want or not argv:
        return False
    # The shell parser reports `/usr/bin/python` as `python`; treat the rule the same way.
    want[0] = want[0].replace("\\", "/").rsplit("/", 1)[-1]
    if rule.decision == Decision.DENY:
        if argv[0] != want[0]:
            return False
        it = iter(argv[1:])
        return all(any(w == a or (w.startswith("-") and _flag_in(w, a)) for a in it) for w in want[1:])
    if wildcard:
        return argv[: len(want)] == want
    return argv == want


def _flag_in(want: str, arg: str) -> bool:
    """`-f` in a deny rule also matches combined short flags like `-fu`."""
    return (len(want) == 2 and want[0] == "-" and arg.startswith("-") and not arg.startswith("--")
            and want[1] in arg[1:])


# ---- path patterns ------------------------------------------------------------------------
def path_rule_matches(rule: Rule, path: Path, root: Path) -> bool:
    """gitignore-style pattern relative to the workspace root, or an absolute / ~ pattern."""
    if rule.pattern is None:
        return True
    pat = rule.pattern
    if pat.startswith("~") or pat.startswith("/") or (len(pat) > 1 and pat[1] == ":"):
        abs_pat = os.path.expanduser(pat).replace("\\", "/")
        target = path.as_posix()
        spec = pathspec.PathSpec.from_lines("gitignore", [abs_pat.lstrip("/")])
        return spec.match_file(target.lstrip("/"))
    try:
        rel = path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return False
    return pathspec.PathSpec.from_lines("gitignore", [pat]).match_file(rel)


def domain_rule_matches(rule: Rule, host: str) -> bool:
    if rule.pattern is None:
        return True
    if not rule.pattern.startswith("domain:"):
        return False
    d = rule.pattern[len("domain:"):].lower()
    return host == d or host.endswith("." + d)


# ---- settings -----------------------------------------------------------------------------
@dataclass
class Settings:
    rules: list[Rule] = field(default_factory=list)
    permission_mode: str = "ask"
    models: dict[str, Any] = field(default_factory=dict)
    egress_allowlist: list[str] = field(default_factory=list)
    hooks: dict[str, Any] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except json.JSONDecodeError as e:
        raise ValueError(f"{path}: invalid JSON ({e})") from e


def settings_files(root: Path, home: Path | None = None) -> list[tuple[Scope, Path]]:
    home = home or Path.home()
    return [("user", home / ".forge" / "settings.json"),
            ("project", root / ".forge" / "settings.json"),
            ("local", root / ".forge" / "settings.local.json")]


def load_settings(root: Path, home: Path | None = None) -> Settings:
    s = Settings()
    for scope, path in settings_files(root, home):
        data = _read_json(path)
        perms = data.get("permissions", {})
        for decision in (Decision.ALLOW, Decision.ASK, Decision.DENY):
            for text in perms.get(decision.value, []):
                s.rules.append(parse_rule(text, decision, scope))
        if "permissionMode" in data:
            s.permission_mode = data["permissionMode"]
        s.models.update(data.get("models", {}))
        s.egress_allowlist += data.get("sandbox", {}).get("egressAllowlist", [])
        for event, hooks in data.get("hooks", {}).items():
            s.hooks.setdefault(event, []).extend(hooks)
        merged_mcp = {**s.raw.get("mcpServers", {}), **data.get("mcpServers", {})}
        s.raw.update(data)
        if merged_mcp:
            s.raw["mcpServers"] = merged_mcp
    s.egress_allowlist = sorted(set(s.egress_allowlist))
    return s
