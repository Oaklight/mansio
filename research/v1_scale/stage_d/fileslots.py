"""Cross-process FIFO slot semaphore built on flock (no daemon). Used for the oracle slots and for the global
in-flight model-request limiter. A holder that dies releases its slot (kernel drops the flock); a waiter that dies
leaves a ticket file that the others reap (dead pid)."""

from __future__ import annotations

import fcntl
import os
import time
from pathlib import Path


class Held:
    def __init__(self, fd, index: int, waited_s: float):
        self._fd, self.index, self.waited_s = fd, index, waited_s

    def release(self) -> None:
        if self._fd is not None:
            try:
                fcntl.flock(self._fd, fcntl.LOCK_UN)
            finally:
                self._fd.close()
                self._fd = None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.release()


def pid_alive(pid: int) -> bool:
    """False if the process is gone OR a zombie (killed but not yet wait()ed by its parent: kill(pid, 0) still succeeds on a
    zombie, which kept a dead holder's ticket alive forever). PermissionError means it exists (another user): alive."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        with open(f"/proc/{pid}/stat", "rb") as f:
            raw = f.read()
        return raw[raw.rindex(b")") + 2:raw.rindex(b")") + 3] not in (b"Z", b"X")  # state char follows ") "
    except (OSError, ValueError):
        return True  # no /proc (not Linux) or a race: fall back to kill(0)'s answer


class FileSlots:
    def __init__(self, root: str | Path, n: int, name: str = "slots", poll_s: float = 0.004):
        if n < 1:
            raise ValueError("slots must be >= 1")
        self.n, self.poll_s = n, poll_s
        self.dir = Path(root) / name
        self.tickets = self.dir / "tickets"
        self.tickets.mkdir(parents=True, exist_ok=True)
        self.counter = self.dir / "counter"

    def _next_ticket(self) -> int:
        with open(self.counter, "a+") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            f.seek(0)
            s = f.read().strip()
            n = int(s) if s else 0
            f.seek(0)
            f.truncate()
            f.write(str(n + 1))
            return n

    def _reap_dead(self) -> None:
        for t in self.tickets.iterdir():
            try:
                raw = t.read_text()
                pid = int(raw or 0)
            except (OSError, ValueError):
                continue
            if pid and pid != os.getpid():
                if not pid_alive(pid):
                    t.unlink(missing_ok=True)
            elif not raw:  # an EMPTY ticket cannot name a live owner: its writer died between create and write (old, non-atomic
                try:       # write); never reap a fresh one (the writer may be mid-write)
                    if time.time() - t.stat().st_mtime > 5.0:
                        t.unlink(missing_ok=True)
                except OSError:
                    pass

    def acquire(self, timeout: float | None = None) -> Held:
        t0 = time.time()
        tid = f"{self._next_ticket():012d}"
        tf = self.tickets / tid
        tmp = self.tickets / f".{tid}.{os.getpid()}"   # atomic publish: a ticket file is never visible empty (SIGKILL between
        tmp.write_text(str(os.getpid()))               # create and write used to leave an unreapable empty ticket -> the queue stalled)
        os.rename(tmp, tf)
        n_poll = 0
        try:
            while True:
                n_poll += 1
                if n_poll % 50 == 0:
                    self._reap_dead()
                names = sorted(n for n in os.listdir(self.tickets) if not n.startswith("."))
                if names and names[0] == tid:
                    for i in range(self.n):
                        fd = open(self.dir / f"slot{i}", "a")
                        try:
                            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        except BlockingIOError:
                            fd.close()
                            continue
                        tf.unlink(missing_ok=True)
                        return Held(fd, i, time.time() - t0)
                if timeout is not None and time.time() - t0 > timeout:
                    raise TimeoutError("slot wait timeout")
                time.sleep(self.poll_s)
        except BaseException:
            tf.unlink(missing_ok=True)
            raise
