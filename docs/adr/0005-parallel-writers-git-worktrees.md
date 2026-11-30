# ADR-005: Parallel writers isolated in git worktrees

- Status: Accepted (updated 2026-11-30 after implementation)
- Date: 2026-11-23

## Context
FR-07: Implementers editing at the same time must each work in a separate git worktree, and the
orchestrator must merge and resolve conflicts itself, escalating only semantic conflicts.

## Decision
All writers started in the same orchestrator turn form one **batch** (`WriterBatch`):

1. **Base snapshot.** `git add -A` into a *private* index file, `write-tree`, `commit-tree`
   parented on HEAD. This captures the folder exactly as it is, including uncommitted and
   untracked work, without touching the user's branch, index or stash.
2. **One worktree per writer** at `.git/forge-worktrees/<session>-<agent>-<id>` on branch
   `forge/<session>/<agent>-<id>`. Inside `.git`, so it never shows up as untracked files.
3. **Writer finishes** → FORGE commits its worktree (FORGE's own author name) and merges the
   branch into an **integration worktree** (`git merge --no-ff`), one at a time (async lock).
4. **Conflict** → a resolver subagent (the Implementer) edits the conflicted files in the
   integration worktree. If no markers remain and it did not answer `SEMANTIC_CONFLICT`, the
   merge is committed. Otherwise the merge is aborted, the branch is **kept** for inspection,
   an `escalation` event is shown, and the Task result is a `SEMANTIC_CONFLICT` error telling
   the orchestrator to ask the user.
5. **Last writer of the batch** applies `git diff base..integration` to the user's folder in
   one `git apply`. Every touched file first goes through the checkpointed write path, so
   `/rewind` undoes the whole batch.
6. Worktrees and merged branches are removed.

Writers wait for the batch outside their parallel slot, so more writers than slots cannot
deadlock. Without git, writers run directly in the folder.

## Consequences
- True isolation without copying the repo; your own work in progress is preserved.
- Writers can't see each other's changes until the merge, so the Architect should split work
  into independent packages.
