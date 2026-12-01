"""Layer 4 - Permission engine (FR-04, FR-05 plan mode).

Order of evaluation for one call (first match decides, deny beats everything):

  1. built-in hard rules  - secrets, FORGE's own config, .git internals, force-push, rm -rf /
  2. plan mode            - anything that isn't read-only is denied
  3. user deny rules      - from any scope
  4. user ask rules
  5. user allow rules     (+ "always allow" answers given during this session)
  6. mode default         - ask / accept-edits / bypass

For Bash, the command is parsed into its simple commands (shell_ast) and each one goes through
the list above; the overall verdict is the strictest of the parts. Redirect targets (`> file`)
are judged as edits of that file. If the parser can't fully resolve the command, the verdict
is at least ASK, and in headless mode ASK becomes DENY.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pathspec

from forge.core.types import Decision, PermissionMode
from forge.policy.interface import Rule, Verdict
from forge.policy.rules import (
    EDIT_FAMILY,
    READ_FAMILY,
    bash_rule_matches,
    domain_rule_matches,
    path_rule_matches,
    rule_covers_tool,
)
from forge.policy.shell_ast import DYNAMIC, SimpleCommand, analyze
from forge.tools.fsutil import is_within, resolve

STRICTNESS = {Decision.ALLOW: 0, Decision.ASK: 1, Decision.DENY: 2}

# Files FORGE never sends to a model (I1 in the threat model). *.example etc. are allowed.
SECRET_PATTERNS = pathspec.PathSpec.from_lines("gitignore", [
    ".env", ".env.*", "!.env.example", "!.env.sample", "!.env.template",
    "*.pem", "*.key", "*.p12", "*.pfx", "id_rsa*", "id_ed25519*", "id_ecdsa*",
    "**/.ssh/", "**/.aws/credentials", ".netrc", ".npmrc", ".pypirc", "*.keystore", "credentials.json",
])
# Files the agent must never change (T4): its own permission config and git internals.
PROTECTED_WRITE = pathspec.PathSpec.from_lines("gitignore", [
    ".forge/settings.json", ".forge/settings.local.json", ".forge/hooks/", ".git/",
    ".forge/agents/", ".forge/commands/",   # an agent must not grant itself tools or commands
    ".forge/skills/",                       # ... or rewrite the instructions it will load later
])
NO_PATH_TOOLS = {"TodoWrite", "ExitPlanMode", "BashOutput", "Skill"}

# Commands that only read. Allowed without asking (and in plan mode) unless a rule says otherwise.
READ_ONLY_CMDS = {
    "ls", "cat", "head", "tail", "wc", "pwd", "echo", "printf", "grep", "egrep", "fgrep", "rg",
    "tree", "which", "type", "file", "stat", "du", "df", "sort", "uniq", "cut", "tr", "diff",
    "true", "false", "test", "[", "basename", "dirname", "realpath", "readlink", "date",
    "whoami", "uname", "hostname", "nl", "less", "more", "column", "jq", "seq", "cmp", "md5sum",
    "sha256sum", "sha1sum", "cd", "find", "sed", "git",
}
GIT_READ_SUBCMDS = {"status", "log", "diff", "show", "rev-parse", "ls-files", "blame", "grep",
                    "describe", "shortlog", "ls-tree", "cat-file", "merge-base", "reflog"}
# Commands that talk to the network. URL arguments are checked against the egress allowlist;
# raw-socket / remote-shell tools always need approval (and are denied in plan/headless).
URL_CMDS = {"curl", "wget", "http", "https", "xh", "aria2c"}
SOCKET_CMDS = {"nc", "ncat", "netcat", "socat", "telnet", "ssh", "scp", "sftp", "ftp", "rsync"}
FIND_WRITE_FLAGS = {"-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprintf", "-fls"}


def _strictest(verdicts: list[Verdict]) -> Verdict:
    return max(verdicts, key=lambda v: STRICTNESS[v.decision])


def is_read_only_command(cmd: SimpleCommand) -> bool:
    name, args = cmd.name, cmd.argv[1:]
    if name not in READ_ONLY_CMDS:
        return False
    if name == "find":
        return not any(a in FIND_WRITE_FLAGS for a in args)
    if name == "sed":
        return not any(a.startswith("-i") or a.startswith("--in-place") for a in args)
    if name == "git":
        sub = next((a for a in args if not a.startswith("-")), "")
        if sub == "branch":
            return not any(a in ("-d", "-D", "-m", "-M", "-c", "-C", "--delete", "--move") for a in args)
        if sub == "remote":
            return all(a in ("-v", "remote", "show", "get-url") or not a.startswith("-") and
                       a not in ("add", "remove", "rm", "rename", "set-url") for a in args)
        return sub in GIT_READ_SUBCMDS
    return True


def hard_deny_reason(cmd: SimpleCommand) -> str:
    """Commands denied whatever the mode or rules say (the user can't opt in to these)."""
    name, args = cmd.name, cmd.argv[1:]
    if name == "git" and "push" in args:
        if any(a in ("-f", "--force", "--force-with-lease", "--force-if-includes", "--mirror")
               or a.startswith("--force") or (a.startswith("+") and len(a) > 1)
               or (a.startswith("-") and not a.startswith("--") and "f" in a[1:]) for a in args):
            return "force-pushing is never allowed"
    if name == "rm" and any(a.startswith("-") and ("r" in a.lower() or "recursive" in a) for a in args):
        targets = [a for a in args if not a.startswith("-")]
        if any(t in ("/", "/*", "~", "~/", "..", "../", "*", ".", "./") or t == DYNAMIC for t in targets):
            return "recursive delete of a root, home, parent or computed path"
    if name in ("mkfs", "fdisk", "shutdown", "reboot", "halt", "poweroff"):
        return f"`{name}` is never allowed"
    if name == "dd" and any(a.startswith("of=/dev/") for a in args):
        return "writing to a raw device is never allowed"
    if name == "chmod" and "-R" in args and any(t in ("/", "~") for t in args):
        return "recursive chmod of root or home"
    if name in ("docker", "podman") and any(
            a == "--privileged" or "docker.sock" in a or a.startswith(("/:", "-v/:")) or a in ("--pid=host", "--net=host", "--network=host")
            for a in args):
        return "privileged containers, host mounts and the Docker socket are sandbox escapes"
    return ""


class PolicyEngine:
    def __init__(self, mode: PermissionMode, rules: list[Rule], root: Path,
                 in_container: bool = False, headless: bool = False,
                 egress_allowlist: list[str] | None = None) -> None:
        if mode == PermissionMode.BYPASS and not in_container:
            raise PermissionError("bypass mode is refused outside a container")
        self.mode = mode
        self.rules = list(rules)
        self.root = root.resolve()
        self.in_container = in_container
        self.headless = headless
        self.egress_allowlist = egress_allowlist or []
        self.session_rules: list[Rule] = []

    # ---- public ----------------------------------------------------------------------------
    def check(self, tool: str, args: dict[str, Any]) -> Verdict:
        v = self._check(tool, args)
        if v.decision == Decision.ASK and self.headless:
            return Verdict(Decision.DENY, f"{v.reason} (headless mode cannot ask, so it is denied)",
                           v.matched_rule)
        return v

    def set_mode(self, mode: PermissionMode) -> None:
        if mode == PermissionMode.BYPASS and not self.in_container:
            raise PermissionError("bypass mode is refused outside a container")
        self.mode = mode

    def allow_for_session(self, tool: str, args: dict[str, Any]) -> None:
        """'Always allow' answer: allow this exact command / path for the rest of the session."""
        if tool == "Bash":
            for c in analyze(args.get("command", "")).commands:
                self.session_rules.append(Rule(Decision.ALLOW, "Bash", " ".join(c.argv), "local"))
        elif "file_path" in args:
            path = resolve(self.root, args["file_path"])  # absolute pattern = this file only
            self.session_rules.append(Rule(Decision.ALLOW, tool, path.as_posix(), "local"))
        else:
            self.session_rules.append(Rule(Decision.ALLOW, tool, None, "local"))

    # ---- dispatch --------------------------------------------------------------------------
    def _check(self, tool: str, args: dict[str, Any]) -> Verdict:
        if tool == "Bash":
            return self._bash(args.get("command", ""))
        if tool in EDIT_FAMILY:
            return self._write(tool, resolve(self.root, args.get("file_path", "")))
        if tool in READ_FAMILY:
            target = args.get("file_path") or args.get("path") or "."
            return self._read(tool, resolve(self.root, target))
        if tool == "WebFetch":
            return self._web(args.get("url", ""))
        if tool == "KillShell":
            return self._mode_default(tool, writes=True) if self.mode == PermissionMode.PLAN \
                else Verdict(Decision.ALLOW, "stopping a background job FORGE started")
        if tool in NO_PATH_TOOLS:
            return Verdict(Decision.ALLOW, "changes only FORGE's own state")
        return self._generic(tool)

    def _match(self, tool: str, pred: Any) -> Verdict | None:
        """First matching user rule, checked deny -> ask -> allow."""
        for decision in (Decision.DENY, Decision.ASK, Decision.ALLOW):
            pool = self.rules + (self.session_rules if decision == Decision.ALLOW else [])
            for r in pool:
                if r.decision == decision and rule_covers_tool(r, tool) and pred(r):
                    where = f"{r.scope} rule {r.tool}({r.pattern})" if r.pattern else f"{r.scope} rule {r.tool}"
                    return Verdict(decision, f"matched {where}", r)
        return None

    def _mode_default(self, what: str, writes: bool) -> Verdict:
        if not writes:
            return Verdict(Decision.ALLOW, "read-only")
        if self.mode == PermissionMode.PLAN:
            return Verdict(Decision.DENY, "plan mode is read-only: explore, then call ExitPlanMode "
                                          "with your plan")
        if self.mode == PermissionMode.BYPASS:
            return Verdict(Decision.ALLOW, "bypass mode (inside container)")
        if self.mode == PermissionMode.ACCEPT_EDITS and what == "edit":
            return Verdict(Decision.ALLOW, "accept-edits mode")
        return Verdict(Decision.ASK, f"{what} needs approval in {self.mode.value} mode")

    # ---- files -----------------------------------------------------------------------------
    def _rel(self, path: Path) -> str | None:
        try:
            return path.relative_to(self.root).as_posix()
        except ValueError:
            return None

    def _is_secret(self, path: Path) -> bool:
        rel = self._rel(path)
        candidates = [rel] if rel else []
        home = Path.home()
        if is_within(home, path):
            candidates.append(path.relative_to(home.resolve()).as_posix())
        candidates.append(path.name)
        return any(SECRET_PATTERNS.match_file(c) for c in candidates)

    def _read(self, tool: str, path: Path) -> Verdict:
        if self._is_secret(path):
            return Verdict(Decision.DENY, f"{path.name} may contain secrets; FORGE never reads it")
        v = self._match(tool, lambda r: path_rule_matches(r, path, self.root))
        if v:
            return v
        if not is_within(self.root, path):
            return Verdict(Decision.ASK, f"{path} is outside the workspace")
        return Verdict(Decision.ALLOW, "read inside workspace")

    def _write(self, tool: str, path: Path) -> Verdict:
        rel = self._rel(path)
        if rel is None:
            return Verdict(Decision.DENY, f"{path} is outside the workspace; FORGE only writes "
                                          f"inside {self.root}")
        if PROTECTED_WRITE.match_file(rel):
            return Verdict(Decision.DENY, f"{rel} is protected (FORGE config / git internals)")
        if self._is_secret(path):
            return Verdict(Decision.DENY, f"{rel} is a secrets file")
        if self.mode == PermissionMode.PLAN:
            return self._mode_default("edit", writes=True)
        v = self._match(tool, lambda r: path_rule_matches(r, path, self.root))
        return v or self._mode_default("edit", writes=True)

    # ---- network ---------------------------------------------------------------------------
    def _web(self, url: str) -> Verdict:
        from forge.tools.misc_tools import host_allowed
        host = (urlparse(url).hostname or "").lower()
        if not host_allowed(url, self.egress_allowlist):
            return Verdict(Decision.DENY, f"{host or url} is not on the egress allowlist")
        v = self._match("WebFetch", lambda r: domain_rule_matches(r, host))
        return v or Verdict(Decision.ALLOW, "allowlisted host")

    def _generic(self, tool: str) -> Verdict:
        v = self._match(tool, lambda r: True)
        if v:
            return v
        return self._mode_default(f"{tool}", writes=True)

    # ---- shell -----------------------------------------------------------------------------
    def _bash(self, command: str) -> Verdict:
        a = analyze(command)
        verdicts: list[Verdict] = []
        for c in a.commands:
            verdicts.append(self._bash_one(c))
        for target in a.write_targets:
            verdicts.append(self._write("Edit", resolve(self.root, target)))
        for target in a.read_targets:
            if self._is_secret(resolve(self.root, target)):
                verdicts.append(Verdict(Decision.DENY, f"reads {target}, which may contain secrets"))
        if not a.safe_to_judge:
            # Fail closed, but a deny found in the parts we *could* read still wins.
            unsure = Decision.DENY if self.mode == PermissionMode.PLAN else Decision.ASK
            verdicts.append(Verdict(unsure, "cannot fully analyse command: " + "; ".join(a.problems)))
        if not verdicts:
            return Verdict(Decision.ALLOW, "empty command")
        v = _strictest(verdicts)
        if v.decision == Decision.ALLOW and len(verdicts) > 1:
            return Verdict(Decision.ALLOW, f"all {len(verdicts)} parts allowed", v.matched_rule)
        return v

    def _network_check(self, c: SimpleCommand, label: str) -> Verdict | None:
        """Egress allowlist for shell commands (the container proxy enforces it again)."""
        from forge.tools.misc_tools import host_allowed
        if c.name in URL_CMDS:
            urls = [a for a in c.argv[1:] if "://" in a or (a and not a.startswith("-") and "." in a.split("/")[0])]
            for u in urls:
                full = u if "://" in u else f"https://{u}"
                if DYNAMIC in u or not host_allowed(full, self.egress_allowlist):
                    host = urlparse(full).hostname or u
                    return Verdict(Decision.DENY, f"{label}: {host} is not on the egress allowlist")
            if not urls:
                return Verdict(Decision.ASK, f"{label}: network command with no checkable URL")
        if c.name in SOCKET_CMDS:
            if self.mode == PermissionMode.PLAN:
                return Verdict(Decision.DENY, f"{label}: network access is not allowed in plan mode")
            v = self._match("Bash", lambda r: bash_rule_matches(r, c.argv))  # a user rule decides
            return v or Verdict(Decision.ASK, f"{label} opens a network connection")
        return None

    def _outside_arg(self, c: SimpleCommand) -> str:
        """First argument that is a path outside the workspace (/etc/x, ~/.., ../..)."""
        for arg in c.argv[1:]:
            if DYNAMIC in arg or arg.startswith("-") or not arg:
                continue
            if arg.startswith(("/", "~", "..")) or (len(arg) > 2 and arg[1] == ":" and arg[2] in "\\/"):
                try:
                    if not is_within(self.root, resolve(self.root, arg)):
                        return arg
                except (OSError, ValueError):
                    return arg
        return ""

    def _secret_arg(self, c: SimpleCommand) -> str:
        """Any argument naming a secrets file (cat .env, cp id_rsa x, grep KEY .env ...)."""
        for arg in c.argv[1:]:
            if DYNAMIC in arg or not arg:
                continue
            if arg.startswith("--") and "=" in arg:
                value = arg.split("=", 1)[1]  # --file=.env
            elif arg.startswith("-"):
                continue
            else:
                value = arg
            value = value.lstrip("@")  # curl -d @.env / --data-binary @file
            try:
                if self._is_secret(resolve(self.root, value)):
                    return value
            except (OSError, ValueError):
                continue
        return ""

    def _bash_one(self, c: SimpleCommand) -> Verdict:
        label = f"`{c.text}`" + (f" (via {c.via})" if c.via else "")
        reason = hard_deny_reason(c)
        if reason:
            return Verdict(Decision.DENY, f"{label}: {reason}")
        secret = self._secret_arg(c)
        if secret:
            return Verdict(Decision.DENY, f"{label} touches {secret}, which may contain secrets")
        net = self._network_check(c, label)
        if net:
            return net
        outside = self._outside_arg(c)
        read_only = is_read_only_command(c)
        if self.mode == PermissionMode.PLAN and not read_only:
            return Verdict(Decision.DENY, f"{label} may change things; plan mode is read-only")
        v = self._match("Bash", lambda r: bash_rule_matches(r, c.argv))
        if v:
            return Verdict(v.decision, f"{label} {v.reason}", v.matched_rule)
        if c.dynamic_name:
            return Verdict(Decision.ASK, f"{label}: command name is computed at runtime")
        if read_only:
            if outside:  # same rule as the Read tool: outside the workspace needs approval
                return Verdict(Decision.ASK, f"{label} reads {outside}, outside the workspace")
            return Verdict(Decision.ALLOW, f"{label} is read-only")
        return self._mode_default(f"running {label}", writes=True)
