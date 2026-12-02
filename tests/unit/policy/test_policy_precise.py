"""Exact behaviour of the shell parser's wrapper handling and the policy engine's built-in checks.

Written from mutation-testing results: each case pins one flag, one branch or one boundary so that
a small change to the security code (a flag dropped from a set, `<` turned into `<=`, `and` into
`or`) makes a test fail.
"""
from pathlib import Path

import pytest

from forge.core.types import Decision as D
from forge.core.types import PermissionMode as M
from forge.policy.engine import (
    FIND_WRITE_FLAGS,
    GIT_READ_SUBCMDS,
    READ_ONLY_CMDS,
    SOCKET_CMDS,
    URL_CMDS,
    PolicyEngine,
    hard_deny_reason,
    is_read_only_command,
)
from forge.policy.interface import Rule
from forge.policy.shell_ast import (
    DYNAMIC,
    SimpleCommand,
    _find_exec,
    _strip_wrapper,
    _xargs_inner,
    analyze,
)


def C(*argv: str) -> SimpleCommand:
    return SimpleCommand(list(argv))


# ---- shell_ast: wrappers, xargs, find -exec -------------------------------------------------
@pytest.mark.parametrize("name, flag", [
    *[("sudo", f) for f in ("-u", "-g", "-C", "-D", "-h", "-p", "-r", "-t", "-U")],
    *[("timeout", f) for f in ("-s", "--signal", "-k", "--kill-after")],
    ("nice", "-n"), *[("ionice", f) for f in ("-c", "-n", "-t")],
    *[("env", f) for f in ("-u", "-C", "-S")], *[("stdbuf", f) for f in ("-i", "-o", "-e")],
])
def test_wrapper_flags_that_take_a_value(name, flag):
    args = [flag, "VALUE", "rm", "x"] if name != "timeout" else [flag, "VALUE", "5", "rm", "x"]
    assert _strip_wrapper(name, args) == ["rm", "x"]


def test_wrapper_edge_cases():
    assert _strip_wrapper("sudo", ["-E", "rm", "x"]) == ["rm", "x"]          # flag without value
    assert _strip_wrapper("sudo", ["--", "-rm", "x"]) == ["-rm", "x"]        # -- ends the options
    assert _strip_wrapper("nohup", ["-u", "x", "rm"]) == ["x", "rm"]         # -u takes no value for nohup
    assert _strip_wrapper("env", ["A=1", "B=2", "rm", "x"]) == ["rm", "x"]
    assert _strip_wrapper("sudo", ["A=1", "rm"]) == ["A=1", "rm"]            # only env skips assignments
    assert _strip_wrapper("timeout", ["10", "rm", "x"]) == ["rm", "x"]
    assert _strip_wrapper("timeout", [DYNAMIC, "rm"]) == ["rm"]
    assert _strip_wrapper("nice", ["10", "rm"]) == ["10", "rm"]              # only timeout has a duration
    assert _strip_wrapper("timeout", ["rm", "x"]) == ["rm", "x"]
    assert _strip_wrapper("sudo", []) == []
    assert _strip_wrapper("sudo", ["-u"]) == []
    assert _strip_wrapper("env", ["--", "A=1", "rm"]) == ["A=1", "rm"]


@pytest.mark.parametrize("flag", ["-I", "-i", "-n", "-P", "-L", "-l", "-d", "-a", "-E", "-e", "-s",
                                  "--max-args", "--max-procs", "--delimiter", "--arg-file", "--replace"])
def test_xargs_flags_that_take_a_value(flag):
    assert _xargs_inner([flag, "V", "rm", "-f"]) == ["rm", "-f"]


def test_xargs_edge_cases():
    assert _xargs_inner(["-0", "rm"]) == ["rm"]
    assert _xargs_inner(["-0"]) == ["echo"]       # xargs with no command runs echo
    assert _xargs_inner([]) == ["echo"]
    assert _xargs_inner(["rm", "-n", "1"]) == ["rm", "-n", "1"]   # flags after the command belong to it


@pytest.mark.parametrize("flag", ["-exec", "-execdir", "-ok", "-okdir", "-x", "--exec"])
@pytest.mark.parametrize("end", [";", "+", "\\;"])
def test_find_exec_forms(flag, end):
    assert _find_exec([".", "-name", "*.py", flag, "rm", "{}", end, "-print"]) == [["rm", "{}"]]


def test_find_exec_edge_cases():
    assert _find_exec([".", "-exec", ";"]) == []                          # empty -exec
    assert _find_exec([".", "-exec", "rm", "{}"]) == [["rm", "{}"]]       # missing terminator
    assert _find_exec(["-exec", "a", ";", "-exec", "b", "+"]) == [["a"], ["b"]]
    assert _find_exec([".", "-name", "x"]) == []


def test_analyze_reaches_hidden_commands():
    names = lambda cmd: [c.name for c in analyze(cmd).commands]  # noqa: E731
    assert names("sudo -u root rm -rf /") == ["sudo", "rm"]
    assert names("find . -exec rm {} \\;") == ["find", "rm"]
    assert analyze("find . -exec rm {} \\;").commands[1].via == "find -exec"
    assert analyze("ls | xargs rm").commands[-1].argv == ["rm", DYNAMIC]
    assert analyze("ls | xargs rm").commands[-1].via == "xargs"
    assert analyze("sudo rm x").commands[1].via == "sudo"
    assert names("/usr/bin/env rm x") == ["env", "rm"]
    assert analyze("bash -lc 'rm x'").commands[1].via == "bash -c"
    assert names("bash --login x.sh") == ["bash"]
    assert analyze("bash --login x.sh").problems
    assert analyze("eval rm x").commands[1].via == "eval"
    assert analyze("source x.sh").problems and analyze(". x.sh").problems
    assert analyze("echo hi > out.txt").write_targets == ["out.txt"]
    assert analyze("echo hi > /dev/null").write_targets == []
    assert analyze("echo hi >> a 2>&1").write_targets == ["a"]
    assert analyze('echo hi > "$F"').problems
    assert analyze('bash -c "$X"').problems
    assert analyze("$CMD x").problems


# ---- hard denies ------------------------------------------------------------------------------
@pytest.mark.parametrize("argv", [
    ("git", "push", "-f"), ("git", "push", "--force"), ("git", "push", "--force-with-lease"),
    ("git", "push", "--force-if-includes"), ("git", "push", "--mirror"), ("git", "push", "--forcex"),
    ("git", "push", "origin", "+main"), ("git", "push", "-uf", "origin", "main"),
])
def test_force_push_is_always_denied(argv):
    assert hard_deny_reason(C(*argv)) == "force-pushing is never allowed"


@pytest.mark.parametrize("argv", [
    ("git", "push"), ("git", "push", "origin", "main"), ("git", "push", "-u", "origin", "main"),
    ("git", "push", "+"), ("git", "push", "--set-upstream"), ("git", "fetch", "-f"), ("git", "-f", "status"),
])
def test_normal_push_is_not_hard_denied(argv):
    assert hard_deny_reason(C(*argv)) == ""


@pytest.mark.parametrize("target", ["/", "/*", "~", "~/", "..", "../", "*", ".", "./", DYNAMIC])
@pytest.mark.parametrize("flag", ["-r", "-R", "-rf", "-fr", "--recursive"])
def test_recursive_delete_of_dangerous_targets(target, flag):
    assert hard_deny_reason(C("rm", flag, target)) == "recursive delete of a root, home, parent or computed path"


@pytest.mark.parametrize("argv", [
    ("rm", "-rf", "build"), ("rm", "-f", "/"), ("rm", "/"), ("rm", "-rf", "./build"), ("rmdir", "/"),
])
def test_ordinary_deletes_are_not_hard_denied(argv):
    assert hard_deny_reason(C(*argv)) == ""


@pytest.mark.parametrize("name", ["mkfs", "fdisk", "shutdown", "reboot", "halt", "poweroff"])
def test_never_allowed_programs(name):
    assert hard_deny_reason(C(name, "x")) == f"`{name}` is never allowed"


def test_other_hard_denies():
    assert hard_deny_reason(C("dd", "if=x", "of=/dev/sda")) == "writing to a raw device is never allowed"
    assert hard_deny_reason(C("dd", "if=x", "of=disk.img")) == ""
    assert hard_deny_reason(C("chmod", "-R", "777", "/")) == "recursive chmod of root or home"
    assert hard_deny_reason(C("chmod", "-R", "777", "~")) == "recursive chmod of root or home"
    assert hard_deny_reason(C("chmod", "777", "/")) == ""
    assert hard_deny_reason(C("chmod", "-R", "755", "src")) == ""


@pytest.mark.parametrize("name", ["docker", "podman"])
@pytest.mark.parametrize("arg", ["--privileged", "/var/run/docker.sock:/s", "/:/host", "-v/:/h",
                                 "--pid=host", "--net=host", "--network=host"])
def test_container_escapes(name, arg):
    assert hard_deny_reason(C(name, "run", arg, "img")) == \
        "privileged containers, host mounts and the Docker socket are sandbox escapes"


def test_ordinary_container_runs_are_not_hard_denied():
    assert hard_deny_reason(C("docker", "run", "-v", "./src:/src", "img")) == ""
    assert hard_deny_reason(C("kubectl", "--privileged")) == ""


# ---- read-only command detection ---------------------------------------------------------------
@pytest.mark.parametrize("name", sorted(READ_ONLY_CMDS - {"find", "sed", "git"}))
def test_every_read_only_command(name):
    assert is_read_only_command(C(name, "x"))


def test_read_only_command_sets_are_exactly_these():
    # Adding a command here is a security decision: it can then run without asking.
    assert len(READ_ONLY_CMDS) == 50
    assert GIT_READ_SUBCMDS == {"status", "log", "diff", "show", "rev-parse", "ls-files", "blame", "grep",
                                "describe", "shortlog", "ls-tree", "cat-file", "merge-base", "reflog"}
    assert FIND_WRITE_FLAGS == {"-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprintf", "-fls"}
    assert URL_CMDS == {"curl", "wget", "http", "https", "xh", "aria2c"}
    assert SOCKET_CMDS == {"nc", "ncat", "netcat", "socat", "telnet", "ssh", "scp", "sftp", "ftp", "rsync"}


@pytest.mark.parametrize("flag", sorted(FIND_WRITE_FLAGS))
def test_find_with_a_write_flag_is_not_read_only(flag):
    assert not is_read_only_command(C("find", ".", flag))
    assert is_read_only_command(C("find", ".", "-name", "x"))


@pytest.mark.parametrize("argv, ro", [
    (("sed", "-n", "1p", "f"), True), (("sed", "-i", "s/a/b/", "f"), False),
    (("sed", "-i.bak", "s/a/b/", "f"), False), (("sed", "--in-place", "s/a/b/", "f"), False),
    (("git", "status"), True), (("git", "-C", "status"), True), (("git", "commit"), False), (("git",), False),
    (("git", "branch"), True), (("git", "branch", "-a"), True),
    *[(("git", "branch", f, "x"), False) for f in ("-d", "-D", "-m", "-M", "-c", "-C", "--delete", "--move")],
    (("git", "remote", "-v"), True), (("git", "remote", "show", "origin"), True),
    (("git", "remote", "get-url", "origin"), True),
    *[(("git", "remote", s, "x"), False) for s in ("add", "remove", "rm", "rename", "set-url")],
    (("git", "remote", "--verbose"), False),
    (("rm", "x"), False), (("python", "x"), False),
])
def test_read_only_special_cases(argv, ro):
    assert is_read_only_command(C(*argv)) is ro


@pytest.mark.parametrize("sub", sorted(GIT_READ_SUBCMDS))
def test_git_read_subcommands(sub):
    assert is_read_only_command(C("git", sub))


# ---- engine helpers ----------------------------------------------------------------------------
@pytest.fixture
def eng(tmp_path: Path) -> PolicyEngine:
    (tmp_path / ".env").write_text("K=1")
    return PolicyEngine(M.ASK, [], tmp_path, egress_allowlist=["pypi.org", "github.com"])


def test_outside_arg(eng):
    assert eng._outside_arg(C("cat", "/etc/passwd")) == "/etc/passwd"
    assert eng._outside_arg(C("cat", "~/.bashrc")) == "~/.bashrc"
    assert eng._outside_arg(C("cat", "../x")) == "../x"
    assert eng._outside_arg(C("cat", "-n", "/etc/hosts")) == "/etc/hosts"     # flags are skipped
    assert eng._outside_arg(C("cat", "src/x", "/etc/a", "/etc/b")) == "/etc/a"  # first one wins
    assert eng._outside_arg(C("cat", "src/x")) == ""
    assert eng._outside_arg(C("cat", DYNAMIC, "")) == ""
    assert eng._outside_arg(C("cat", str(eng.root / "a.txt"))) == ""          # absolute but inside
    assert eng._outside_arg(C("cat", "./../x")) == ""                         # not checked: no leading ..
    assert eng._outside_arg(C("cat", "C:/Windows/x")) in ("C:/Windows/x", "")  # drive path (Windows only)
    assert eng._outside_arg(C("cat", "a:")) == ""


def test_secret_arg(eng):
    assert eng._secret_arg(C("cat", ".env")) == ".env"
    assert eng._secret_arg(C("curl", "-d", "@.env", "x")) == ".env"
    assert eng._secret_arg(C("curl", "--data-binary=@.env")) == ".env"
    assert eng._secret_arg(C("cp", "id_rsa", "x")) == "id_rsa"
    assert eng._secret_arg(C("cat", "-n", ".env.example")) == ""
    assert eng._secret_arg(C("cat", "--file=x.txt")) == ""
    assert eng._secret_arg(C("tool", "--config=.env")) == ".env"   # found by mutation testing
    assert eng._secret_arg(C("tool", "--x=")) == ""
    assert eng._secret_arg(C("cat", DYNAMIC, "")) == ""
    assert eng._secret_arg(C("cat", "-.env")) == ""


@pytest.mark.parametrize("argv, decision", [
    (("curl", "https://pypi.org/simple"), None), (("curl", "pypi.org/simple"), None),
    (("curl", "https://api.github.com/x"), None), (("wget", "https://evil.com"), D.DENY),
    (("curl", "evil.com/x"), D.DENY), (("curl", DYNAMIC), D.ASK), (("curl", "-s", "-o", "out"), D.ASK),
    (("curl",), D.ASK), (("ssh", "host"), D.ASK), (("nc", "-l", "80"), D.ASK), (("ls", "evil.com"), None),
])
def test_network_check(eng, argv, decision):
    v = eng._network_check(C(*argv), "L")
    assert (v.decision if v else None) == decision


def test_network_messages_and_plan_mode(eng):
    assert eng._network_check(C("curl", "https://evil.com/x"), "L").reason == "L: evil.com is not on the egress allowlist"
    assert eng._network_check(C("curl", "-s"), "L").reason == "L: network command with no checkable URL"
    assert eng._network_check(C("ssh", "h"), "L").reason == "L opens a network connection"
    eng.rules.append(Rule(D.ALLOW, "Bash", "ssh h", "user"))
    assert eng._network_check(C("ssh", "h"), "L").decision == D.ALLOW            # a user rule decides
    eng.set_mode(M.PLAN)
    v = eng._network_check(C("ssh", "h"), "L")
    assert (v.decision, v.reason) == (D.DENY, "L: network access is not allowed in plan mode")


def test_allow_for_session(eng):
    eng.allow_for_session("Bash", {"command": "npm test && npm run lint"})
    assert [r.pattern for r in eng.session_rules] == ["npm test", "npm run lint"]
    assert all(r.decision == D.ALLOW and r.tool == "Bash" and r.scope == "local" for r in eng.session_rules)
    eng.allow_for_session("Edit", {"file_path": "src/a.py"})
    assert eng.session_rules[-1] == Rule(D.ALLOW, "Edit", (eng.root / "src/a.py").as_posix(), "local")
    eng.allow_for_session("mcp__gh__list", {})
    assert eng.session_rules[-1] == Rule(D.ALLOW, "mcp__gh__list", None, "local")
    eng.allow_for_session("Bash", {})
    assert len(eng.session_rules) == 4
    assert eng.check("Bash", {"command": "npm test"}).decision == D.ALLOW
    assert eng.check("Bash", {"command": "npm publish"}).decision == D.ASK


def test_web_fetch_rules(eng):
    assert eng.check("WebFetch", {"url": "https://pypi.org/x"}).decision == D.ALLOW
    assert eng.check("WebFetch", {"url": "https://evil.com/x"}).decision != D.ALLOW
    assert eng.check("WebFetch", {"url": ""}).decision != D.ALLOW


def test_code_search_is_read_only(eng):
    """Found on the first real (Ollama) run: CodeSearch asked for approval like a write."""
    for mode in (M.ASK, M.ACCEPT_EDITS, M.PLAN):
        eng.set_mode(mode)
        assert eng.check("CodeSearch", {"query": "divide"}).decision == D.ALLOW
