"""Exact semantics of rule parsing and matching (written to kill surviving mutants)."""
import pytest

from forge.core.types import Decision as D
from forge.policy.interface import Rule
from forge.policy.rules import (
    _flag_in,
    bash_rule_matches,
    domain_rule_matches,
    parse_rule,
    path_rule_matches,
    rule_covers_tool,
)


def test_parse_rule_shapes():
    assert parse_rule("Bash", D.ALLOW, "user") == Rule(D.ALLOW, "Bash", None, "user")
    assert parse_rule("  Bash(git status)  ", D.DENY, "local") == Rule(D.DENY, "Bash", "git status", "local")
    assert parse_rule("Edit()", D.ASK, "project").pattern is None          # empty pattern = whole tool
    assert parse_rule("Bash( npm test )", D.ALLOW, "user").pattern == "npm test"
    assert parse_rule("Bash(echo (x))", D.ALLOW, "user").pattern == "echo (x)"  # inner parens kept
    assert parse_rule("Weird(", D.ALLOW, "user").tool == "Weird("            # not a pattern form


@pytest.mark.parametrize("rule_tool, tool, covered", [
    ("Edit", "Edit", True), ("Edit", "Write", True), ("Edit", "MultiEdit", True), ("Edit", "Read", False),
    ("Write", "Edit", False), ("Read", "Read", True), ("Read", "Glob", True), ("Read", "Grep", True),
    ("Read", "LS", True), ("Read", "Edit", False), ("Grep", "Read", False), ("Bash", "Bash", True),
    ("mcp__gh", "mcp__gh__list", True), ("mcp__gh", "mcp__ghx__list", False), ("mcp__gh", "mcp__gh", True),
    ("mcp__gh__list", "mcp__gh__list", True), ("gh", "mcp__gh__list", False),
])
def test_rule_covers_tool(rule_tool, tool, covered):
    assert rule_covers_tool(Rule(D.ALLOW, rule_tool, None, "user"), tool) is covered


@pytest.mark.parametrize("pattern, decision, argv, match", [
    (None, D.ALLOW, ["anything"], True),
    ("npm test", D.ALLOW, ["npm", "test"], True),
    ("npm test", D.ALLOW, ["npm", "test", "--x"], False),
    ("npm test", D.ALLOW, ["npm"], False),
    ("npm test:*", D.ALLOW, ["npm", "test"], True),
    ("npm test:*", D.ALLOW, ["npm", "test", "-w"], True),
    ("npm test:*", D.ALLOW, ["npm", "tests"], False),
    ("npm test:*", D.ALLOW, ["npx", "test"], False),
    ("npm test:*", D.ALLOW, [], False),
    (":*", D.ALLOW, ["ls"], False),
    ("git push --force:*", D.DENY, ["git", "push", "origin", "--force"], True),
    ("git push --force:*", D.DENY, ["git", "--force", "push"], False),       # order matters
    ("git push --force:*", D.DENY, ["git", "push", "origin"], False),
    ("git push --force:*", D.DENY, ["gitx", "push", "--force"], False),
    ("rm -r:*", D.DENY, ["rm", "-rf", "x"], True),                          # combined short flags
    ("rm -r:*", D.DENY, ["rm", "-f", "x"], False),
    ("rm -r:*", D.DENY, ["rm", "--recursive-ish", "x"], False),
    ("git push -f:*", D.ALLOW, ["git", "push", "-fu"], False),              # allow rules stay strict
])
def test_bash_rule_matching(pattern, decision, argv, match):
    assert bash_rule_matches(Rule(decision, "Bash", pattern, "user"), argv) is match


def test_flag_in():
    assert _flag_in("-f", "-uf") and _flag_in("-f", "-f")
    assert not _flag_in("-f", "--force") and not _flag_in("-f", "-u")
    assert not _flag_in("--force", "-f") and not _flag_in("-f", "f") and not _flag_in("-fx", "-fx-")


def test_path_rules(tmp_path):
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    r = lambda p: Rule(D.ALLOW, "Edit", p, "user")  # noqa: E731
    assert path_rule_matches(r(None), root / "x", root)
    assert path_rule_matches(r("src/**"), root / "src" / "a" / "b.py", root)
    assert not path_rule_matches(r("src/**"), root / "lib" / "b.py", root)
    assert path_rule_matches(r("*.md"), root / "docs" / "x.md", root)
    assert not path_rule_matches(r("src/**"), tmp_path / "elsewhere" / "src" / "x", root)  # outside root
    abs_pat = (root / "src").as_posix() + "/**"
    assert path_rule_matches(r(abs_pat), root / "src" / "z.py", root)
    assert not path_rule_matches(r(abs_pat), root / "lib" / "z.py", root)


def test_domain_rules():
    r = lambda p: Rule(D.ALLOW, "WebFetch", p, "user")  # noqa: E731
    assert domain_rule_matches(r(None), "a.com")
    assert domain_rule_matches(r("domain:docs.python.org"), "docs.python.org")
    assert domain_rule_matches(r("domain:python.org"), "docs.python.org")
    assert not domain_rule_matches(r("domain:python.org"), "notpython.org")
    assert not domain_rule_matches(r("docs.python.org"), "docs.python.org")  # needs the domain: prefix
