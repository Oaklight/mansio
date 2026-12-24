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
    """Shared/exclusive file lock with a `timing.pending` flag. The flag records the pid and time of the waiting timing
    session; a flag whose owner is dead or older than `stale_s` is ignored and removed, so a crashed timing session can never
    block shared holders. Both acquire calls take a timeout and raise TimeoutError instead of waiting forever."""

    def __init__(self, root: str | Path, poll_s: float = 0.01, stale_s: float = 3600.0, timeout_s: float = 7200.0):
        self.dir = Path(root)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.lock, self.pending, self.poll_s = self.dir / "phase.lock", self.dir / "timing.pending", poll_s
        self.stale_s, self.timeout_s = stale_s, timeout_s

    def _open(self) -> int:
        return os.open(self.lock, os.O_RDWR | os.O_CREAT, 0o600)

    def _pending_live(self) -> bool:
        """True if a live timing session waits. A stale flag (dead pid, too old, unreadable) is removed."""
        try:
            raw = self.pending.read_text().split()
            pid, t = int(raw[0]), float(raw[1])
        except (OSError, ValueError, IndexError):
            pid, t = -1, 0.0
        try:
            st_exists = self.pending.exists()
        except OSError:
            st_exists = False
        if not st_exists:
            return False
        alive = pid > 0
        if alive:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                alive = False
            except PermissionError:
                pass
        if not alive or time.time() - t > self.stale_s:
            try:
                self.pending.unlink()
            except FileNotFoundError:
                pass
            return False
        return True

    def _flock(self, fd: int, mode: int, deadline: float) -> None:
        while True:
            try:
                fcntl.flock(fd, mode | fcntl.LOCK_NB)
                return
            except BlockingIOError:
                if time.time() >= deadline:
                    raise TimeoutError("phase lock timeout")
                time.sleep(self.poll_s)

    def shared(self, timeout_s: float | None = None) -> _Held:
        t0 = time.time()
        deadline = t0 + (self.timeout_s if timeout_s is None else timeout_s)
        while self._pending_live():
            if time.time() >= deadline:
                raise TimeoutError("phase lock timeout (timing session pending)")
            time.sleep(self.poll_s)
        fd = self._open()
        try:
            self._flock(fd, fcntl.LOCK_SH, deadline)
        except BaseException:
            os.close(fd)
            raise
        return _Held(fd, time.time() - t0)

    def exclusive(self, timeout_s: float | None = None) -> _Held:
        t0 = time.time()
        deadline = t0 + (self.timeout_s if timeout_s is None else timeout_s)
        fd = self._open()
        self.pending.write_text(f"{os.getpid()} {time.time()}\n")
        try:
            self._flock(fd, fcntl.LOCK_EX, deadline)
        except BaseException:
            os.close(fd)
            try:
                self.pending.unlink()
            except FileNotFoundError:
                pass
            raise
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
