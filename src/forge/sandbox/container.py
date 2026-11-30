"""Layer 7 - Container sandbox (ADR-008): run every shell command inside a locked-down container.

    forge --sandbox container          (or "sandbox": {"mode": "container"} in settings)

Layout (Docker or Podman, rootless recommended):

    ┌─────────────── forge-internal (docker network --internal: NO internet) ───────────────┐
    │  forge-sandbox-<id>                      forge-proxy-<id>  ──(also on bridge)──▶ internet
    │  repo at /workspace (rw), rest read-only    egress_proxy.py: allowlist only
    │  HTTP(S)_PROXY=http://forge-proxy:3128                                                │
    └───────────────────────────────────────────────────────────────────────────────────────┘

Sandbox container flags: --cap-drop=ALL, --security-opt=no-new-privileges, --read-only root
filesystem (+ small tmpfs for /tmp and $HOME), non-root user, --pids-limit, --memory, --cpus,
no Docker socket, only the repo mounted. Because the internal network has no route out, a
program that ignores HTTP_PROXY simply has no network at all.

The persistent shell is `docker exec -i <container> bash`, reusing LocalShell's protocol; only
paths are translated (host repo path <-> /workspace).
"""
from __future__ import annotations

import shutil
import subprocess
import uuid
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from forge.sandbox.shell import LocalShell

WORKDIR = "/workspace"
PROXY_PORT = 3128
DEFAULT_IMAGE = "forge-sandbox:latest"
PROXY_IMAGE = "python:3.12-slim"


def container_runtime() -> str | None:
    for rt in ("podman", "docker"):
        if shutil.which(rt):
            return rt
    return None


@dataclass
class ContainerConfig:
    image: str = DEFAULT_IMAGE
    allowlist: list[str] = field(default_factory=list)
    memory: str = "4g"
    cpus: str = "2"
    pids: int = 512
    runtime: str = "docker"


class ContainerSandbox:
    def __init__(self, root: Path, cfg: ContainerConfig) -> None:
        self.root = root.resolve()
        self.cfg = cfg
        self.id = uuid.uuid4().hex[:8]
        self.network = f"forge-internal-{self.id}"
        self.sandbox_name = f"forge-sandbox-{self.id}"
        self.proxy_name = f"forge-proxy-{self.id}"
        self.started = False

    # ---- docker argv (pure functions: unit-tested without Docker) ---------------------------
    def network_argv(self) -> list[str]:
        return [self.cfg.runtime, "network", "create", "--internal", self.network]

    def proxy_argv(self) -> list[str]:
        proxy_src = Path(__file__).with_name("egress_proxy.py")
        return [self.cfg.runtime, "run", "-d", "--rm", "--name", self.proxy_name,
                "--network", self.network, "--network-alias", "forge-proxy",
                "--cap-drop=ALL", "--security-opt=no-new-privileges", "--read-only",
                "--user", "65534:65534", "--memory", "256m", "--pids-limit", "64",
                "-v", f"{proxy_src}:/proxy/egress_proxy.py:ro",
                PROXY_IMAGE, "python", "/proxy/egress_proxy.py", "--port", str(PROXY_PORT),
                "--allow", *self.cfg.allowlist]

    def proxy_connect_argv(self) -> list[str]:
        # second network: the proxy (and only the proxy) can reach the outside world
        return [self.cfg.runtime, "network", "connect", "bridge", self.proxy_name]

    def sandbox_argv(self) -> list[str]:
        proxy = f"http://forge-proxy:{PROXY_PORT}"
        return [self.cfg.runtime, "run", "-d", "--rm", "--name", self.sandbox_name,
                "--network", self.network,
                "--cap-drop=ALL", "--security-opt=no-new-privileges", "--read-only",
                "--tmpfs", "/tmp:rw,size=512m", "--tmpfs", "/home/forge:rw,size=256m",  # noqa: S108 - path inside the container
                "--user", "1000:1000", "--memory", self.cfg.memory, "--cpus", self.cfg.cpus,
                "--pids-limit", str(self.cfg.pids),
                "-e", f"HTTP_PROXY={proxy}", "-e", f"HTTPS_PROXY={proxy}",
                "-e", f"http_proxy={proxy}", "-e", f"https_proxy={proxy}",
                "-e", "NO_PROXY=localhost,127.0.0.1", "-e", "HOME=/home/forge",
                "-e", "FORGE_IN_CONTAINER=1",
                "-v", f"{self.root}:{WORKDIR}:rw", "-w", WORKDIR,
                self.cfg.image, "sleep", "infinity"]

    def shell_argv(self) -> list[str]:
        return [self.cfg.runtime, "exec", "-i", "-w", WORKDIR, self.sandbox_name,
                "bash", "--noprofile", "--norc"]

    # ---- lifecycle -------------------------------------------------------------------------
    def _run(self, argv: list[str]) -> None:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=180)
        if r.returncode != 0:
            raise RuntimeError(f"{' '.join(argv[:3])}: {r.stderr.strip()}")

    def start(self) -> None:
        for argv in (self.network_argv(), self.proxy_argv(), self.proxy_connect_argv(), self.sandbox_argv()):
            self._run(argv)
        self.started = True

    def stop(self) -> None:
        for argv in ([self.cfg.runtime, "rm", "-f", self.sandbox_name, self.proxy_name],
                     [self.cfg.runtime, "network", "rm", self.network]):
            subprocess.run(argv, capture_output=True, timeout=60, check=False)
        self.started = False

    def to_container(self, host_path: Path) -> str:
        try:
            rel = host_path.resolve().relative_to(self.root)
        except ValueError as e:
            raise ValueError(f"{host_path} is outside the sandboxed workspace") from e
        return str(PurePosixPath(WORKDIR) / rel.as_posix())

    def to_host(self, container_path: str) -> str:
        p = PurePosixPath(container_path)
        if p == PurePosixPath(WORKDIR) or PurePosixPath(WORKDIR) in p.parents:
            return str(self.root / p.relative_to(WORKDIR))
        return container_path


class ContainerShell(LocalShell):
    """LocalShell protocol over `docker exec -i ... bash`. State files live in the repo's
    .forge/shell folder, which is visible inside the container at /workspace/.forge/shell."""

    init_extra = "echo $$ > /tmp/forge-shell.pid\n"

    def __init__(self, sandbox: ContainerSandbox, state_dir: Path, cwd: Path | None = None) -> None:
        super().__init__(cwd or sandbox.root, state_dir)  # cwd: a subagent's worktree, if any
        self.sandbox = sandbox

    def shell_argv(self) -> list[str]:
        return self.sandbox.shell_argv()

    def cpath(self, p: Path) -> str:
        return self.sandbox.to_container(p)

    def host_cwd(self, reported: str) -> str:
        return self.sandbox.to_host(reported)

    def _signal_int(self) -> None:
        # docker exec does not forward signals reliably: interrupt bash's children inside.
        subprocess.run([self.sandbox.cfg.runtime, "exec", self.sandbox.sandbox_name, "sh", "-c",
                        "pkill -INT -P $(cat /tmp/forge-shell.pid) 2>/dev/null || true"],
                       capture_output=True, timeout=10, check=False)
