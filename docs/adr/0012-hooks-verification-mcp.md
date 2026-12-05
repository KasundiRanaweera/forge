# ADR-012: Hooks, self-verification and MCP share the single tool chokepoint

- Status: Accepted (updated 2026-12-06)
- Date: 2026-11-30

## Context
FR-11 (hooks), FR-12 (MCP client and server) and FR-13 (self-verification) each add a new way
for actions to happen. Each new path is a new way around the safety rules if it bypasses them.

## Decision
None of them gets its own execution path; all go through `ToolRuntime.dispatch`:

- **Hooks** run *inside* the chokepoint: `PreToolUse` after the permission check (a hook can
  block but never grant), `PostToolUse` after success. `UserPromptSubmit`, `Stop`,
  `SubagentStop`, `PreCompact` and `SessionStart` run in the loop / context engine. Protocol: JSON on stdin; exit
  2 blocks with stderr as the reason; any other non-zero exit is reported but does not block
  (a broken hook must not brick FORGE). Hook scripts are run with bash on every platform.
- **Self-verification** runs the checks as ordinary `Bash` tool calls, so policy, hooks and
  checkpoints apply. Commands detected from repo files (package.json scripts) are repo content
  and are NOT trusted automatically; if denied, the report says "not permitted".
- **MCP client** tools are named `mcp__<server>__<tool>` (they can never shadow `Edit`), default
  to ASK, and their output is wrapped as untrusted. A server's own `readOnlyHint` is ignored for
  permissions because the server is not trusted.
- **MCP server** (`forge --mcp-server`) dispatches every call through the same runtime,
  headless and in plan mode by default.

## Consequences
- One place to audit and test; the red-team suite covers MCP-borne injections too.
- Verification in headless CI needs explicit allow rules for the test command (e.g.
  `Bash(uv run pytest:*)`), which is deliberate.
