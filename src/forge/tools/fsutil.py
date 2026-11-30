"""Filesystem helpers shared by the file tools: path resolution and atomic writes."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path


def resolve(root: Path, file_path: str) -> Path:
    """Absolute, symlink-resolved path. Relative paths are taken from the workspace root."""
    p = Path(os.path.expanduser(file_path))
    if not p.is_absolute():
        p = root / p
    return p.resolve()


def is_within(root: Path, path: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def atomic_write(path: Path, data: bytes) -> None:
    """Write via temp file + fsync + os.replace, so the file is either fully old or fully new.

    There is no `await` in here, so an Esc interrupt (asyncio cancellation) can never land
    halfway through a write.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = path.stat().st_mode & 0o7777 if path.exists() else None
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".forge-tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def detect_newline(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"
