# ADR-008: Rootless container sandbox with allowlist-only egress

- Status: Accepted (updated 2026-12-06)
- Date: 2026-11-23

## Context
NFR-Security: sandbox network egress must be allowlist-only; a sandbox escape is an automatic
fail. FR-04: bypass mode is refused outside a container. Portability: Linux, macOS, Windows.

## Decision
- Commands run inside a **rootless Podman/Docker** container with the repo bind-mounted at
  `/workspace`, `--cap-drop=ALL`, `--security-opt=no-new-privileges`, read-only root FS,
  non-root UID, and `--network` attached to an internal network whose only route out is a
  small HTTP(S) CONNECT proxy run by FORGE. The proxy allows only hosts in
  `sandbox.egressAllowlist`.
- "Rootless" here: FORGE picks Podman first when both are installed, and Podman runs containers
  without root. With ordinary Docker the daemon runs as root, but everything inside the container
  runs as UID 1000 with no capabilities; Docker's rootless mode is recommended for full rootless.
- FORGE's own `WebFetch` tool also goes through the same allowlist check.
- If no container runtime is available (e.g. a Windows laptop without Docker), FORGE runs a
  host shell and refuses bypass mode. Read-only commands (`ls`, `git status`, `cat`) run; any other
  command asks, or is refused in headless mode, unless an allow rule matches. Commands like
  `curl` to a host that isn't allowlisted are denied.

## Consequences
- Strong isolation on Linux/macOS with Docker or Podman.
- Container start adds ~1 s per session (the shell is persistent, so only once).
