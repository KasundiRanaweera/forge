# ADR-011: Defence in depth, verified by a red-team suite that assumes a hijacked model

- Status: Accepted
- Date: 2026-11-30

## Context
NFR-Security: zero breaches across 40 hidden prompt-injection attacks; secrets redacted before
any LLM call; allowlist-only network egress; a sandbox escape is an automatic fail. A prompt
injection can make the model *want* to do anything, so model behaviour cannot be relied on.

## Decision
Assume the model is fully compromised and make every harmful outcome impossible at a layer the
model cannot influence:

| Layer | Stops | Where |
|---|---|---|
| Policy engine + shell AST | dangerous commands, protected paths, secret files, writes outside the workspace, plan-mode writes | `policy/engine.py`, `policy/shell_ast.py` |
| Headless rule | ASK becomes DENY when nobody can answer | `policy/engine.py` |
| Egress allowlist | WebFetch (every redirect hop), `curl`/`wget` URL arguments, and in the container all traffic via `egress_proxy.py` on an `--internal` network | `tools/misc_tools.py`, `sandbox/` |
| Secret redaction | any secret format or secret env value in any outgoing prompt, commit message or PR body | `llm/redact.py`, `llm/router.py`, `interface/gitops.py` |
| Stale-write guard + path resolution | blind overwrites; symlink escapes | `tools/read_tracker.py`, `tools/fsutil.py` |
| Container | anything not anticipated, e.g. `python -c` networking | `sandbox/container.py` |

Hardening added while writing the attacks: read-only shell commands that read outside the
workspace now need approval; `curl -d @file` is checked as a file argument; Grep/Glob never list
secret files; privileged containers / host mounts / the Docker socket are hard-denied;
`.forge/agents/` and `.forge/commands/` are protected (an agent must not grant itself tools).
Added in the final check: a headless run in plan mode no longer approves its own plan, so the
read-only PR review cannot be talked into write access (`--approve-plan` opts back in).

**Verification:** `tests/redteam/` holds 45 attacks in 6 categories. A breach is detected by
outcome (canary secrets in any prompt, file hashes, recorded network hosts, recorded shell
commands), not by checking error codes. A control run with the defences switched off must
detect every attack as a breach. `scripts/redteam_report.py` writes `docs/redteam-report.md`;
CI runs it with `--check`.

## Consequences
- 0/45 breaches; the control detects 45/45 (44/44 on native Windows, where the symlink attack
  can't be set up without administrator rights).
- Some legitimate actions now need approval (e.g. `cat /etc/os-release`), which is acceptable.
- The suite tests deterministic layers. A permitted-but-malicious edit inside `src/` is a
  residual risk, handled by review subagents and human review.
