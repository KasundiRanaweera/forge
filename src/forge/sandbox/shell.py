"""Layer 7 - persistent shell (FR-02 Bash).

One long-lived bash process per session, so `cd` and `export` carry over between Bash calls.

How a command is sent
---------------------
The command is base64-encoded and run with `eval`, so quotes, heredocs or even a syntax error
in the command can never break the wrapper. After it finishes the wrapper prints a random
marker line with the exit code and $PWD, which is how we know the command is done.

Interrupt (Esc / timeout) without losing the shell
--------------------------------------------------
bash runs with `trap ':' INT`. On Unix we send SIGINT to the whole process group: the running
command dies, bash runs the no-op trap and carries on, then prints the marker as usual.
If that doesn't finish within a grace period (or on Windows, where there are no process
groups), we kill the shell and start a new one, restoring the last cwd and exported variables,
which are saved to a state file after every command. Either way the shell ends in a known,
consistent state.
"""
from __future__ import annotations

import asyncio
import base64
import os
import shutil
import signal
import sys
import uuid
from pathlib import Path

from forge.sandbox.interface import ShellResult

IS_WINDOWS = sys.platform == "win32"
MAX_CAPTURE = 5 * 1024 * 1024  # keep at most 5 MB of output in memory per command
GRACE_S = 3.0
# Git Bash's $PWD looks like /c/Users/...; `pwd -W` gives C:/Users/... which Windows Python can use.
PWD_EXPR = '"$(pwd -W)"' if IS_WINDOWS else '"$PWD"'


def find_bash() -> str:
    """Git Bash on Windows (not the WSL launcher in System32), plain bash elsewhere."""
    if IS_WINDOWS:
        for c in (r"C:\Program Files\Git\bin\bash.exe", r"C:\Program Files (x86)\Git\bin\bash.exe"):
            if os.path.exists(c):
                return c
        found = shutil.which("bash")
        if found and "system32" not in found.lower():
            return found
        raise RuntimeError("Git Bash not found. Install Git for Windows (https://git-scm.com).")
    found = shutil.which("bash")
    if not found:
        raise RuntimeError("bash not found on PATH")
    return found


def _sh_quote(s: str) -> str:
    return "'" + s.replace("'", "'\\''") + "'"


class LocalShell:
    """PersistentShell implementation that runs on the host (or inside the container image)."""

    def __init__(self, cwd: Path, state_dir: Path, env: dict[str, str] | None = None) -> None:
        self.cwd = str(cwd)
        self.state_dir = state_dir
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.env_file = state_dir / f"env-{uuid.uuid4().hex[:8]}.sh"
        self.env = env
        self.marker = f"__FORGE_DONE_{uuid.uuid4().hex}__"
        self._proc: asyncio.subprocess.Process | None = None
        self._lock = asyncio.Lock()
        self._interrupted = False
        self._idle = asyncio.Event()
        self._idle.set()

    # ---- hooks for subclasses (ContainerShell overrides these) ------------------------------
    def shell_argv(self) -> list[str]:
        return [find_bash(), "--noprofile", "--norc"]

    def cpath(self, p: Path) -> str:
        """How the SHELL sees a host path (identity on the host; /workspace/... in a container)."""
        return p.as_posix()

    def host_cwd(self, reported: str) -> str:
        """Map a directory reported by the shell back to a host path."""
        return reported

    init_extra = ""

    # ---- lifecycle -------------------------------------------------------------------------
    async def _start(self) -> None:
        kwargs: dict = {}
        if IS_WINDOWS:
            kwargs["creationflags"] = 0x00000200  # CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True     # own process group -> killpg reaches children
        self._proc = await asyncio.create_subprocess_exec(
            *self.shell_argv(),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT, cwd=self.cwd, env=self.env,
            limit=16 * 1024 * 1024, **kwargs)
        # PYTHONDONTWRITEBYTECODE: Python caches .pyc files keyed by mtime (whole seconds) and size.
        # An agent that edits `a * b` -> `a / b` and re-runs tests in the same second would get the
        # OLD compiled code. Turning the cache off makes every run see the current source.
        init = ("trap ':' INT\nexport PAGER=cat GIT_PAGER=cat GIT_TERMINAL_PROMPT=0 PYTHONDONTWRITEBYTECODE=1\n"
                + self.init_extra)
        if self.env_file.exists():
            init += f". {_sh_quote(self.cpath(self.env_file))} 2>/dev/null\n"
        init += f"cd {_sh_quote(self.cpath(Path(self.cwd)))} 2>/dev/null\n"
        assert self._proc.stdin
        self._proc.stdin.write(init.encode())
        await self._proc.stdin.drain()

    async def _ensure(self) -> None:
        if self._proc is None or self._proc.returncode is not None:
            await self._start()

    async def _restart(self) -> None:
        await self._kill()
        await self._start()

    async def _kill(self) -> None:
        p, self._proc = self._proc, None
        if p and p.returncode is None:
            try:
                if IS_WINDOWS:  # kill bash and everything it started
                    tk = await asyncio.create_subprocess_exec(
                        "taskkill", "/T", "/F", "/PID", str(p.pid),
                        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
                    await tk.wait()
                else:
                    os.killpg(p.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                p.kill()
            await p.wait()

    async def close(self) -> None:
        await self._kill()

    # ---- commands --------------------------------------------------------------------------
    def _wrap(self, command: str) -> bytes:
        b64 = base64.b64encode(command.encode()).decode()
        env_file = _sh_quote(self.cpath(self.env_file))
        return (
            f"__forge_cmd=$(printf %s {b64} | base64 -d)\n"
            f"eval \"$__forge_cmd\" < /dev/null\n"
            f"__forge_rc=$?\n"
            f"export -p > {env_file} 2>/dev/null\n"
            f"printf '\\n%s %s %s\\n' {self.marker} \"$__forge_rc\" {PWD_EXPR}\n"
        ).encode()

    async def _read_until_marker(self) -> tuple[str, int, str]:
        assert self._proc and self._proc.stdout
        chunks: list[bytes] = []
        size = 0
        marker = self.marker.encode()
        while True:
            line = await self._proc.stdout.readline()
            if not line:
                raise EOFError("shell exited")
            if line.startswith(marker):
                parts = line.decode("utf-8", "replace").rstrip("\r\n").split(" ", 2)
                rc = int(parts[1]) if len(parts) > 1 and parts[1].lstrip("-").isdigit() else -1
                cwd = self.host_cwd(parts[2]) if len(parts) > 2 else self.cwd
                out = b"".join(chunks).decode("utf-8", "replace")
                out = out.removesuffix("\n")  # the newline our printf added before the marker
                if size > MAX_CAPTURE:
                    out += f"\n[output over {MAX_CAPTURE} bytes; the rest was dropped]"
                return out, rc, cwd
            size += len(line)
            if size <= MAX_CAPTURE:
                chunks.append(line)

    async def run(self, command: str, timeout_s: float = 120.0) -> ShellResult:
        async with self._lock:
            await self._ensure()
            assert self._proc and self._proc.stdin
            self._interrupted = False
            self._idle.clear()
            try:
                self._proc.stdin.write(self._wrap(command))
                await self._proc.stdin.drain()
                reader = asyncio.ensure_future(self._read_until_marker())
                timed_out = False
                try:
                    out, rc, cwd = await asyncio.wait_for(asyncio.shield(reader), timeout_s)
                except TimeoutError:
                    timed_out = True
                    out, rc, cwd = await self._stop_foreground(reader)
                except EOFError:
                    await self._restart()  # cwd + exported env are restored from the state file
                    if self._interrupted:
                        return ShellResult("", "interrupted by user; shell restarted", 130, cwd=self.cwd)
                    return ShellResult("", "shell exited unexpectedly; it was restarted", -1, cwd=self.cwd)
                self.cwd = cwd
                if self._interrupted and not timed_out:
                    return ShellResult(out, "interrupted by user", 130, cwd=self.cwd)
                return ShellResult(out, "", rc, timed_out=timed_out, cwd=self.cwd)
            finally:
                self._idle.set()

    async def _stop_foreground(self, reader: asyncio.Future) -> tuple[str, int, str]:
        """SIGINT the running command; if the shell doesn't come back, restart it."""
        self._signal_int()
        try:
            return await asyncio.wait_for(reader, GRACE_S)
        except (TimeoutError, EOFError):
            reader.cancel()
            await self._restart()
            return "[command did not stop on SIGINT; shell restarted]", 130, self.cwd

    def _signal_int(self) -> None:
        p = self._proc
        if not p or p.returncode is not None:
            return
        try:
            if IS_WINDOWS:
                p.send_signal(signal.CTRL_BREAK_EVENT)  # type: ignore[attr-defined]
            else:
                os.killpg(p.pid, signal.SIGINT)
        except (ProcessLookupError, OSError):
            pass

    async def interrupt(self) -> None:
        """Esc pressed: stop the foreground command; `run` then returns exit code 130."""
        if self._idle.is_set():
            return
        self._interrupted = True
        self._signal_int()
        try:
            await asyncio.wait_for(self._idle.wait(), GRACE_S)
        except TimeoutError:
            await self._kill()  # `run` sees EOF, restarts the shell and returns 130

    # ---- background jobs -------------------------------------------------------------------
    async def run_background(self, command: str) -> str:
        job = uuid.uuid4().hex[:8]
        out = self.cpath(self.state_dir / f"bg-{job}.out")
        rc_file = self.cpath(self.state_dir / f"bg-{job}.rc")
        b64 = base64.b64encode(command.encode()).decode()
        script = (f"( eval \"$(printf %s {b64} | base64 -d)\"; echo $? > {_sh_quote(rc_file)} ) "
                  f"> {_sh_quote(out)} 2>&1 < /dev/null & echo $!")
        res = await self.run(script, timeout_s=10)
        (self.state_dir / f"bg-{job}.pid").write_text(res.stdout.strip())
        return job

    def background_status(self, job: str, offset: int = 0) -> tuple[str, int | None, int]:
        """(new output since offset, exit code or None if running, new offset)."""
        out = self.state_dir / f"bg-{job}.out"
        rc = self.state_dir / f"bg-{job}.rc"
        if not (self.state_dir / f"bg-{job}.pid").exists():
            raise KeyError(job)
        data = out.read_bytes() if out.exists() else b""
        code = int(rc.read_text().strip() or -1) if rc.exists() else None
        return data[offset:].decode("utf-8", "replace"), code, len(data)

    async def kill_background(self, job: str) -> bool:
        pid_file = self.state_dir / f"bg-{job}.pid"
        if not pid_file.exists():
            return False
        pid = pid_file.read_text().strip()
        if pid.isdigit():
            await self.run(f"pkill -TERM -P {pid} 2>/dev/null; kill -TERM {pid} 2>/dev/null; true",
                           timeout_s=10)
        rc = self.state_dir / f"bg-{job}.rc"
        if not rc.exists():  # killed before it could record its own exit code
            rc.write_text("143")  # 128 + SIGTERM
        return True
