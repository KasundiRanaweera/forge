# ADR-005: Parallel writers isolated in git worktrees

- Status: Accepted
- Date: 2026-11-23

## Context
FR-07: Implementers editing at the same time must each work in a separate git worktree, and the
orchestrator must merge and resolve conflicts itself.

## Decision
- The session starts on branch `forge/<session-id>`. Each writer gets
  `git worktree add .forge/worktrees/<task-id> -b forge/<session-id>/<task-id>`.
- Each writer has its own persistent shell whose cwd is its worktree, and its own read-tracker,
  so stale-write protection works per worktree.
- Merge order: smallest diff first. `git merge --no-ff`; on conflict, conflicted hunks plus both
  task summaries go to a resolver Implementer. The result must pass the verification commands;
  if not after 2 attempts, the conflict is classed as semantic and escalated to the user (in
  headless mode: exit code 1 with the conflict in the report).
- Worktrees are removed after merge; `git worktree prune` on startup cleans crashed sessions.

## Consequences
- True isolation without copying the repo.
- Writers can't see each other's changes until merge, so the Architect must split work into
  independent packages.
