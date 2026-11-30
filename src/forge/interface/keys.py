"""Watch for a bare Esc key while the agent is working (FR-01 interrupt).

Runs in a background thread so it works while asyncio is busy streaming or running a tool.
Arrow keys also start with ESC, so an ESC followed quickly by more bytes is ignored.
`paused()` hands the terminal back while we prompt the user (permission / plan review).
"""
from __future__ import annotations

import contextlib
import os
import sys
import threading
import time
from collections.abc import Callable, Iterator

IS_WINDOWS = sys.platform == "win32"


class EscWatcher:
    def __init__(self, on_escape: Callable[[], None]) -> None:
        self.on_escape = on_escape
        self._stop = threading.Event()
        self._pause = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if not sys.stdin.isatty():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=1)
            self._thread = None

    @contextlib.contextmanager
    def paused(self) -> Iterator[None]:
        self._pause.set()
        time.sleep(0.06)  # let the reader thread leave raw mode
        try:
            yield
        finally:
            self._pause.clear()

    def _run(self) -> None:
        if IS_WINDOWS:
            self._run_windows()
        else:
            self._run_posix()

    def _run_windows(self) -> None:
        import msvcrt
        while not self._stop.is_set():
            if self._pause.is_set() or not msvcrt.kbhit():
                time.sleep(0.03)
                continue
            ch = msvcrt.getwch()
            if ch in ("\x00", "\xe0"):   # arrow / function key prefix
                msvcrt.getwch()
            elif ch == "\x1b":
                self.on_escape()

    def _run_posix(self) -> None:
        import select
        import termios
        import tty
        fd = sys.stdin.fileno()
        while not self._stop.is_set():
            if self._pause.is_set():
                time.sleep(0.03)
                continue
            old = termios.tcgetattr(fd)
            try:
                tty.setcbreak(fd)
                while not self._stop.is_set() and not self._pause.is_set():
                    r, _, _ = select.select([fd], [], [], 0.05)
                    if not r:
                        continue
                    ch = os.read(fd, 1)
                    if ch != b"\x1b":
                        continue
                    more, _, _ = select.select([fd], [], [], 0.03)
                    if more:
                        os.read(fd, 16)  # escape sequence (arrow key etc.) - ignore
                    else:
                        self.on_escape()
            finally:
                termios.tcsetattr(fd, termios.TCSADRAIN, old)
