"""``touch_presence`` keeps the announced metadata on the backends without a table.

Maildir persists presence in a sidecar file and NATS keeps it in memory; both
used to fall back to a metadata-wiping heartbeat when activity refreshed
``last_seen``.
"""

from __future__ import annotations

import pytest
from mansio.backends.maildir import MaildirBackend
from mansio.bus import Bus


def _check(bus: Bus) -> None:
    bus.heartbeat("agent-1", {"runtime": "claude"}, session_id="s1")
    bus.touch_presence("agent-1", session_id="s1")
    row = bus.user_status("agent-1", session_id="s1")
    assert row is not None and row.metadata == {"runtime": "claude"}
    bus.touch_presence("agent-2")  # a new row starts without metadata
    fresh = bus.user_status("agent-2")
    assert fresh is not None and fresh.metadata is None


def test_maildir_touch_keeps_metadata_and_persists(tmp_path) -> None:
    bus = Bus(backend=MaildirBackend(str(tmp_path / "maildir")))
    try:
        _check(bus)
    finally:
        bus.close()
    reopened = Bus(backend=MaildirBackend(str(tmp_path / "maildir")))
    try:
        row = reopened.user_status("agent-1", session_id="s1")
        assert row is not None and row.metadata == {"runtime": "claude"}
    finally:
        reopened.close()


def test_nats_touch_keeps_metadata() -> None:
    pytest.importorskip("nats")
    from mansio.backends.nats import NATSBackend

    # Presence is held in memory, so no server is needed to exercise it.
    bus = Bus(backend=NATSBackend(url="nats://127.0.0.1:1"))
    _check(bus)
