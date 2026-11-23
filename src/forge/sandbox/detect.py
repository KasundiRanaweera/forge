"""Container detection used to gate `bypass` mode (FR-04)."""
from __future__ import annotations

import os
from pathlib import Path


def running_in_container() -> bool:
    if os.environ.get("FORGE_IN_CONTAINER") == "1":  # set by our own sandbox image
        return True
    if Path("/.dockerenv").exists() or Path("/run/.containerenv").exists():  # docker / podman
        return True
    try:
        cgroup = Path("/proc/1/cgroup").read_text()
    except OSError:
        return False
    return any(k in cgroup for k in ("docker", "containerd", "kubepods", "libpod"))
