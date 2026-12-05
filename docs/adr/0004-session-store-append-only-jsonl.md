# ADR-004: Append-only JSONL session log + content-addressed checkpoints

- Status: Accepted (updated 2026-12-06)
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
- SQLite was considered; rejected because a plain log is easier to inspect, diff and replay,
  and doubles as the replayable transcript required by FR-17.

## Consequences
- Resume = replay the log, then check each unfinished write against the disk (see
  `state/checkpoints.py`).
- Disk use grows with edits. Old sessions and blobs are not deleted automatically yet; removing
  `.forge/sessions/` and `.forge/checkpoints/` by hand is safe when no session is running.
