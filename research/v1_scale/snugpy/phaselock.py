"""Phase lock: builds and gates share the lock, timing sessions take it exclusively so a timing measurement never
overlaps a build of ours (protocol 9). A pending flag stops new shared holders while a timing session waits."""

from __future__ import annotations

import fcntl
import os
import time
from pathlib import Path


class _Held:
    def __init__(self, fd: int, waited: float):
        self._fd, self.waited_s = fd, waited

    def release(self) -> None:
        if self._fd is not None:
            fcntl.flock(self._fd, fcntl.LOCK_UN)
            os.close(self._fd)
            self._fd = None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.release()


class PhaseLock:
    def __init__(self, root: str | Path, poll_s: float = 0.01):
        self.dir = Path(root)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.lock, self.pending, self.poll_s = self.dir / "phase.lock", self.dir / "timing.pending", poll_s

    def _open(self) -> int:
        return os.open(self.lock, os.O_RDWR | os.O_CREAT, 0o600)

    def shared(self) -> _Held:
        t0 = time.time()
        while self.pending.exists():
            time.sleep(self.poll_s)
        fd = self._open()
        fcntl.flock(fd, fcntl.LOCK_SH)
        return _Held(fd, time.time() - t0)

    def exclusive(self) -> _Held:
        t0 = time.time()
        fd = self._open()
        self.pending.touch()
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
        finally:
            pass
        # the pending flag stays until this holder releases; concurrent timing waiters serialise on the flock
        h = _Held(fd, time.time() - t0)
        rel = h.release

        def release_and_clear():
            rel()
            try:
                self.pending.unlink()
            except FileNotFoundError:
                pass
        h.release = release_and_clear  # type: ignore[method-assign]
        return h
