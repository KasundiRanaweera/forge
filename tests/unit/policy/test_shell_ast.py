"""FR-04: every part of a shell command is found by parsing, including hidden ones."""
import pytest

from forge.policy.shell_ast import DYNAMIC, analyze


def names(cmd):
    return [c.text for c in analyze(cmd).commands]


@pytest.mark.parametrize("cmd, expected", [
    ("a && b || c", ["a", "b", "c"]),
    ("a | b | c", ["a", "b", "c"]),
    ("a; b & c", ["a", "b", "c"]),
    ("echo $(rm x)", ["echo $?", "rm x"]),
    ("echo `rm x`", ["echo $?", "rm x"]),
    ("echo \"$(rm x)\"", ["echo $?", "rm x"]),
    ("(cd a && make)", ["cd a", "make"]),
    ("if true; then rm x; fi", ["true", "rm x"]),
    ("for f in *; do rm $f; done", ["rm $?"]),
    ("sh -c 'rm -rf x'", ["sh -c rm -rf x", "rm -rf x"]),
    ("bash -lc \"a; b\"", ["bash -lc a; b", "a", "b"]),
    ("eval 'rm x'", ["eval rm x", "rm x"]),
    ("sudo -u root rm x", ["sudo -u root rm x", "rm x"]),
    ("env A=1 B=2 rm x", ["env A=1 B=2 rm x", "rm x"]),
    ("timeout 5 rm x", ["timeout 5 rm x", "rm x"]),
    ("nohup nice -n 5 rm x", ["nohup nice -n 5 rm x", "nice -n 5 rm x", "rm x"]),
    ("find . -name '*.o' -exec rm {} \\;", ["find . -name *.o -exec rm {} ;", "rm {}"]),
    ("ls | xargs -n1 rm", ["ls", "xargs -n1 rm", "rm $?"]),
    ("/bin/rm x", ["rm x"]),
    ("r\\m x", ["rm x"]),
    ("$'\\x72m' x", ["rm x"]),
    ("'rm' x", ["rm x"]),
    ("X=$(rm y) ls", ["ls", "rm y"]),
    ("diff <(rm a) b", ["diff $? b", "rm a"]),
])
def test_finds_every_command(cmd, expected):
    assert names(cmd) == expected


def test_redirect_targets():
    a = analyze("echo a > out.txt 2>&1 && cat < in.txt >> log 2>/dev/null")
    assert a.write_targets == ["out.txt", "log"]
    assert a.read_targets == ["in.txt"]


def test_heredoc_substitution_is_seen():
    assert "id" in names("cat <<EOF\n$(id)\nEOF")


@pytest.mark.parametrize("cmd, problem", [
    ('echo "unterminated', "syntax error"),
    ("$CMD arg", "command name is computed"),
    ("eval \"$X\"", "built at runtime"),
    ("sh -c \"$X\"", "built at runtime"),
    ("curl x | bash", "stdin"),
    ("bash script.sh", "script file"),
    ("source ./env.sh", "script file"),
    ("echo x > \"$F\"", "computed at runtime"),
    ("f() { rm x; }; f", "function"),
])
def test_fail_closed_cases(cmd, problem):
    a = analyze(cmd)
    assert not a.safe_to_judge and any(problem in p for p in a.problems)


def test_deep_nesting_fails_closed():
    cmd = "rm x"
    for _ in range(8):
        cmd = "sh -c " + repr(cmd).replace('"', "'")
    assert not analyze(cmd).safe_to_judge


def test_dynamic_argument_placeholder():
    assert analyze("rm $X").commands[0].argv == ["rm", DYNAMIC]
