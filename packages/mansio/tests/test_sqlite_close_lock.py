"""``SQLiteBackend.close`` waits for a statement running on another thread."""

from __future__ import annotations

import threading

from mansio.backends import SQLiteBackend


def test_close_waits_for_the_backend_lock(tmp_path) -> None:
    backend = SQLiteBackend(str(tmp_path / "close.db"))
    closed = threading.Event()

    with backend._lock:
        closer = threading.Thread(target=lambda: (backend.close(), closed.set()))
        closer.start()
        # While another thread holds the lock (a statement in flight), close
        # must not touch the connection.
        assert not closed.wait(0.3)
    closer.join(timeout=5)

    assert closed.is_set()
