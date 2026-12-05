# ADR-001: Python 3.12 + uv, CrewAI Flows as orchestration backbone

- Status: Accepted (updated 2026-12-06)
- Date: 2026-11-23

## Context
The brief requires Python 3.12+, `uv`, and CrewAI Flows/Crews as the orchestration backbone.
FORGE needs a dynamic, branching workflow (explore → plan → approve → parallel implement →
merge → verify → loop) rather than a fixed sequential crew.

## Decision
- Use `uv` for dependency management and locking (`uv.lock` committed).
- Use **CrewAI Flows** for the top-level multi-agent workflow: each phase is a `@start` /
  `@listen` / `@router` method on a `ForgeFlow` class, and flow state is a Pydantic model.
- Subagents are defined in `.forge/agents/*.md` and run in FORGE's own loop, not as CrewAI
  `Agent` objects. (The first draft of this ADR used CrewAI agents; ADR-002 explains why that
  part was replaced.)

## Consequences
- The verify → fix loop maps naturally onto a Flow `@router`.
- Flow state is serialisable, which helps resume.
- Some CrewAI internals (its own tool-calling loop, its own prompt layout) do not meet FR-01,
  FR-03, FR-04 or FR-08; those parts are replaced as recorded in ADR-002.
