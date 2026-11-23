# ADR-002: Own agent loop, edit engine, permission engine and compactor (CrewAI bypass)

- Status: Accepted
- Date: 2026-11-23

## Context
The brief says the agent loop, edit engine, permission engine and compactor must be our own
code, and that any code bypassing CrewAI must be justified in an ADR. CrewAI's built-in agent
executor:
- does not expose a hook between "model asked for tool" and "tool runs" where a permission
  check, a PreToolUse hook and a checkpoint can all happen atomically;
- runs tools one at a time, so it cannot do parallel tool calls in one turn (FR-01);
- has no stale-write tracking (FR-03);
- controls prompt order itself, which breaks provider prompt caching (FR-08);
- has no mid-stream cancellation (Esc).

## Decision
CrewAI orchestrates *which* agent runs *when* (Flows). Inside each agent, the model→tool loop
is `forge.orchestrator.loop.AgentLoop`, our own code. Concretely, each CrewAI step calls
`await AgentLoop(spec).run(task)` instead of `Crew.kickoff()` on a tool-using crew.

Bypassed CrewAI parts: the agent executor, tool wrapper, and memory/RAG. Kept: Flow
decorators, Flow state, `@router` branching, event bus for telemetry.

## Consequences
- Full control over safety-critical code paths; each one is unit-testable.
- More code to write and maintain.
- If CrewAI changes its Flow API we only touch `orchestrator/flow.py`.
