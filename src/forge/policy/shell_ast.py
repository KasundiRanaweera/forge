"""FR-04 shell analysis with tree-sitter-bash (ADR-003). No regex is used to judge commands.

`analyze(cmd)` returns every simple command that could run, including those hidden in
`a && b`, pipes, `$(...)`, backticks, subshells, if/for/while bodies, `sh -c '...'`,
`eval ...`, `xargs cmd`, `find -exec cmd` and wrappers like `sudo` / `env` / `timeout`,
plus every file a redirect writes to. Anything we cannot resolve statically (a syntax error,
a command name built from a variable) is reported so the policy engine can fail closed.
"""
from __future__ import annotations

import codecs
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import PurePosixPath

DYNAMIC = "\x00<dynamic>"  # placeholder for an argument whose value depends on runtime state

SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "fish"}
WRAPPERS = {"sudo", "doas", "env", "nohup", "timeout", "nice", "ionice", "time", "command",
            "exec", "stdbuf", "builtin", "chronic", "unbuffer"}
EXPANSION_NODES = {"simple_expansion", "expansion", "command_substitution",
                   "process_substitution", "arithmetic_expansion"}
WRITE_REDIRECTS = {">", ">>", "&>", "&>>", ">|"}
HARMLESS_TARGETS = {"/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty"}
MAX_DEPTH = 5  # nested sh -c / eval levels before we give up and fail closed


@dataclass
class SimpleCommand:
    argv: list[str]
    via: str = ""  # how we reached it, e.g. "sh -c", "sudo", "xargs" (for explanations)

    @property
    def name(self) -> str:
        return self.argv[0] if self.argv else ""

    @property
    def text(self) -> str:
        return " ".join("$?" if a == DYNAMIC else a for a in self.argv)

    @property
    def dynamic_name(self) -> bool:
        return not self.argv or DYNAMIC in self.argv[0]


@dataclass
class ShellAnalysis:
    commands: list[SimpleCommand] = field(default_factory=list)
    write_targets: list[str] = field(default_factory=list)  # files written by > >> etc.
    read_targets: list[str] = field(default_factory=list)   # files read by <
    problems: list[str] = field(default_factory=list)       # reasons to fail closed

    @property
    def safe_to_judge(self) -> bool:
        return not self.problems


@lru_cache(maxsize=1)
def _parser():  # type: ignore[no-untyped-def]
    # tree-sitter-bash ships the compiled grammar inside the wheel: no download at runtime.
    import tree_sitter_bash
    from tree_sitter import Language, Parser
    return Parser(Language(tree_sitter_bash.language()))


# ---- word values --------------------------------------------------------------------------
def _unescape_word(s: str) -> str:
    out, i = [], 0
    while i < len(s):
        if s[i] == "\\" and i + 1 < len(s):
            out.append(s[i + 1])
            i += 2
        else:
            out.append(s[i])
            i += 1
    return "".join(out)


def word_value(node) -> str:  # type: ignore[no-untyped-def]
    """Literal value of a word node as bash would see it, or DYNAMIC if it has expansions."""
    t = node.type
    text = node.text.decode("utf-8", "replace")
    if t in ("word", "number", "command_name"):
        if t == "command_name" and node.named_child_count:
            return word_value(node.named_children[0])
        if any(c.type in EXPANSION_NODES for c in node.children):
            return DYNAMIC
        return _unescape_word(text)
    if t == "raw_string":
        return text[1:-1]
    if t == "ansi_c_string":
        try:
            return codecs.decode(text[2:-1], "unicode_escape")
        except UnicodeDecodeError:
            return DYNAMIC
    if t == "string":
        parts = []
        for c in node.named_children:
            if c.type == "string_content":
                parts.append(c.text.decode("utf-8", "replace").replace('\\"', '"').replace("\\\\", "\\"))
            else:
                return DYNAMIC
        return "".join(parts)
    if t == "concatenation":
        vals = [word_value(c) for c in node.named_children]
        return DYNAMIC if any(DYNAMIC in v for v in vals) else "".join(vals)
    if t in EXPANSION_NODES:
        return DYNAMIC
    return DYNAMIC  # unknown node kinds are treated as unknown values (fail closed)


# ---- analysis -----------------------------------------------------------------------------
def analyze(command: str) -> ShellAnalysis:
    out = ShellAnalysis()
    _analyze_into(command, out, depth=0, via="")
    return out


def _analyze_into(command: str, out: ShellAnalysis, depth: int, via: str) -> None:
    if depth > MAX_DEPTH:
        out.problems.append("command nests sh -c / eval too deeply to analyse")
        return
    tree = _parser().parse(command.encode("utf-8"))
    if tree.root_node.has_error:
        out.problems.append("command has a syntax error or construct the parser can't read")
    _walk(tree.root_node, out, depth, via)


def _walk(node, out: ShellAnalysis, depth: int, via: str) -> None:  # type: ignore[no-untyped-def]
    if node.type == "command":
        _command(node, out, depth, via)
    elif node.type == "file_redirect":
        _redirect(node, out)
    elif node.type == "function_definition":
        out.problems.append("defines a shell function")
    for child in node.children:
        _walk(child, out, depth, via)


def _redirect(node, out: ShellAnalysis) -> None:  # type: ignore[no-untyped-def]
    op = next((c.type for c in node.children if not c.is_named), "")
    dest = node.child_by_field_name("destination")
    if dest is None or dest.type == "number":
        return
    target = word_value(dest)
    if op in ("<", "<>") and DYNAMIC not in target:
        out.read_targets.append(target)
    if op not in WRITE_REDIRECTS:
        return
    if target == DYNAMIC or DYNAMIC in target:
        out.problems.append("redirects output to a file whose name is computed at runtime")
    elif target not in HARMLESS_TARGETS:
        out.write_targets.append(target)


def _command(node, out: ShellAnalysis, depth: int, via: str) -> None:  # type: ignore[no-untyped-def]
    name_node = node.child_by_field_name("name")
    if name_node is None:
        return  # pure assignment like `X=1`; any $(...) inside is found by the walk
    argv = [word_value(name_node)]
    for i, child in enumerate(node.children):
        if node.field_name_for_child(i) == "argument":
            argv.append(word_value(child))
    _record(argv, out, depth, via)


def _record(argv: list[str], out: ShellAnalysis, depth: int, via: str) -> None:
    if not argv:
        return
    if DYNAMIC in argv[0]:
        out.problems.append("the command name is computed at runtime")
        out.commands.append(SimpleCommand(argv, via))
        return
    argv = [PurePosixPath(argv[0]).name if "/" in argv[0] else argv[0]] + argv[1:]  # /bin/rm -> rm
    cmd = SimpleCommand(argv, via)
    out.commands.append(cmd)
    name, args = argv[0], argv[1:]

    if name in SHELLS:
        # -c, and combined short flags like -lc / -ec
        flag = next((i for i, a in enumerate(args)
                     if a.startswith("-") and not a.startswith("--") and "c" in a[1:]), None)
        if flag is not None and flag + 1 < len(args):
            _nested(args[flag + 1], out, depth, f"{name} -c")
        else:  # `bash script.sh` or `curl ... | bash`
            out.problems.append(f"`{name}` runs a script file or stdin that can't be inspected")
        return
    if name == "eval":
        _nested(" ".join(args), out, depth, "eval")
        return
    if name in ("source", "."):
        out.problems.append(f"`{name}` runs a script file that can't be inspected")
        return
    if name in WRAPPERS:
        inner = _strip_wrapper(name, args)
        if inner:
            _record(inner, out, depth, name)
        return
    if name == "xargs":
        inner = _xargs_inner(args)
        if inner:
            _record(inner + [DYNAMIC], out, depth, "xargs")
        return
    if name in ("find", "fd"):
        for inner in _find_exec(args):
            _record(inner, out, depth, f"{name} -exec")


def _nested(script: str, out: ShellAnalysis, depth: int, via: str) -> None:
    if DYNAMIC in script:
        out.problems.append(f"`{via}` runs a script built at runtime")
        return
    _analyze_into(script, out, depth + 1, via)


def _strip_wrapper(name: str, args: list[str]) -> list[str]:
    """Argument list of the command a wrapper like sudo/env/timeout runs."""
    i = 0
    takes_value = {"sudo": {"-u", "-g", "-C", "-D", "-h", "-p", "-r", "-t", "-U"},
                   "timeout": {"-s", "--signal", "-k", "--kill-after"},
                   "nice": {"-n"}, "ionice": {"-c", "-n", "-t"}, "env": {"-u", "-C", "-S"},
                   "stdbuf": {"-i", "-o", "-e"}}.get(name, set())
    while i < len(args):
        a = args[i]
        if a == "--":
            i += 1
            break
        if a.startswith("-"):
            i += 2 if a in takes_value else 1
            continue
        if name == "env" and "=" in a:
            i += 1
            continue
        if name == "timeout" and (a[:1].isdigit() or a == DYNAMIC):
            i += 1  # the duration
            break
        break
    return args[i:]


def _xargs_inner(args: list[str]) -> list[str]:
    takes_value = {"-I", "-i", "-n", "-P", "-L", "-l", "-d", "-a", "-E", "-e", "-s",
                   "--max-args", "--max-procs", "--delimiter", "--arg-file", "--replace"}
    i = 0
    while i < len(args) and args[i].startswith("-"):
        i += 2 if args[i] in takes_value else 1
    return args[i:] or ["echo"]


def _find_exec(args: list[str]) -> list[list[str]]:
    found, i = [], 0
    while i < len(args):
        if args[i] in ("-exec", "-execdir", "-ok", "-okdir", "-x", "--exec"):
            j = i + 1
            while j < len(args) and args[j] not in (";", "+", "\\;"):
                j += 1
            if j > i + 1:
                found.append(args[i + 1:j])
            i = j
        i += 1
    return found
