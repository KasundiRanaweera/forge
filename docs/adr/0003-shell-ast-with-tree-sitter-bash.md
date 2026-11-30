# ADR-003: Shell command analysis with tree-sitter-bash, not regex

- Status: Accepted
- Date: 2026-11-23

## Context
FR-04 requires shell commands to be judged by parsing an AST, never regex, with every part of
`a && b`, `$(…)`, pipes, redirects and `sh -c '…'` checked. Options considered:

| Option | Notes |
|---|---|
| `shlex` | Tokeniser only; no structure for `&&`, subshells, substitutions. Rejected. |
| `bashlex` | Real parser but unmaintained, fails on many modern constructs. |
| **tree-sitter-bash** | Maintained, error-tolerant, fast, same library we already use for the code index. |

## Decision
Parse with tree-sitter-bash (the `tree-sitter-bash` wheel, which bundles the compiled grammar so nothing is downloaded at runtime; `tree-sitter-language-pack` was dropped because it fetches grammars from GitHub on first use, which timed out on Windows). Walk the tree and extract every `command` node, including those
inside `command_substitution`, `process_substitution`, `subshell`, pipelines and lists. For
`sh|bash|zsh -c "<str>"`, `eval "<str>"` and `xargs <cmd>`, recursively parse the string
argument. Redirect targets (`> file`) are treated as Write operations on that path.

Fail closed: if the tree has any `ERROR` node, or a command name is itself dynamic
(`$CMD args`), the verdict is at least `ask` (and `deny` in headless mode).

For native Windows PowerShell we classify with a small conservative allowlist of read-only
cmdlets and fall back to `ask` for everything else (documented limitation).

## Consequences
- Reliable against chaining/obfuscation attacks in the red-team suite.
- One parser dependency shared across the code index and policy engine.
