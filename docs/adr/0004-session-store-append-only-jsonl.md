# ADR-004: Append-only JSONL session log + content-addressed checkpoints

- Status: Accepted
- Date: 2026-11-23

## Context
FR-10 requires `/rewind` of conversation and files, and resume after `kill -9` with no lost
edits. NFR-Reliability requires atomic session writes.

## Decision
- One JSONL file per session; each record is a single line, written with `O_APPEND` and
  followed by `fsync`. A torn last line (from kill -9) is detected by JSON parse failure and
  dropped on load.
- File snapshots are stored as content-addressed blobs (`sha256`) so identical content is
  stored once. The "before" blob is written and fsynced **before** the edit happens.
- Every file write itself is atomic: temp file in the same directory → fsync → `os.replace`.
- Small metadata files (session index) are rewritten with the same temp+rename pattern.
- SQLite was considered; rejected because a plain log is easier to inspect, diff and replay,
  and doubles as the replayable transcript required by FR-17.

## Consequences
- Resume = replay log + reconcile working tree against last `after_sha`.
- Disk use grows with edits; blobs older than 7 days with no live session are garbage-collected.
