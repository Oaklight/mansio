"""Cross-backend conformance for the optional Presenceable capability.

MemoryBackend, SQLiteBackend, and MaildirBackend must expose the same
presence semantics:

- one row per ``(user_id, session_id)``;
- the empty session id is the user-level row;
- a lookup without a session prefers the user-level row and falls back to
  that user's newest session row;
- metadata written by a heartbeat is readable afterwards and one session's
  heartbeat does not disturb another row;
- ``delete_presence`` removes every row of one user and returns the count;
- a heartbeat advances ``last_seen``.

NATS is covered behind ``NATS_URL``.  Its presence store is process-local
rather than persisted, so only the shared row and lookup contract is
asserted.  The module is hermetic: an autouse fixture removes every
``MANSIO_*`` variable, while ``NATS_URL`` remains the explicit opt-in.
"""

from __future__ import annotations

import contextlib
import os
import socket
import time
import urllib.parse
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from mansio.backend_ports import Presenceable
from mansio.backends import MemoryBackend
from mansio.backends.maildir import MaildirBackend
from mansio.backends.sqlite import SQLiteBackend
from mansio_core.types import UserPresence

_LOCAL_BACKENDS = ("memory", "sqlite", "maildir")


@pytest.fixture(autouse=True)
def _clear_mansio_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep ambient Mansio settings out of these backend tests."""
    for name in tuple(os.environ):
        if name.startswith("MANSIO_"):
            monkeypatch.delenv(name, raising=False)


@pytest.fixture(params=_LOCAL_BACKENDS)
def backend(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Presenceable]:
    """Yield each locally hosted Presenceable backend."""
    instance: MemoryBackend | SQLiteBackend | MaildirBackend
    if request.param == "memory":
        instance = MemoryBackend()
    elif request.param == "sqlite":
        instance = SQLiteBackend(str(tmp_path / "presence-conformance.db"))
    else:
        instance = MaildirBackend(str(tmp_path / "maildir"))
    try:
        assert isinstance(instance, Presenceable)
        yield instance
    finally:
        instance.close()


class _PresenceConformance:
    """Assertions shared by every Presenceable backend."""

    def test_heartbeat_records_a_user_level_row(self, backend: Presenceable) -> None:
        backend.heartbeat("alice", metadata={"display_name": "Alice"})

        rows = backend.users()
        assert len(rows) == 1
        row = rows[0]
        assert isinstance(row, UserPresence)
        assert row.user_id == "alice"
        assert row.session_id == ""
        assert row.metadata == {"display_name": "Alice"}
        assert row.status == "online"

    def test_heartbeat_metadata_is_read_back(self, backend: Presenceable) -> None:
        metadata = {"display_name": "Alice", "capabilities": ["search", "queue"]}
        backend.heartbeat("alice", metadata=metadata)

        row = backend.user_status("alice")
        assert row is not None
        assert row.metadata == metadata

    def test_heartbeat_replaces_metadata(self, backend: Presenceable) -> None:
        backend.heartbeat("alice", metadata={"version": 1})
        backend.heartbeat("alice", metadata={"version": 2})

        row = backend.user_status("alice")
        assert row is not None
        assert row.metadata == {"version": 2}

    def test_heartbeat_none_clears_metadata(self, backend: Presenceable) -> None:
        backend.heartbeat("alice", metadata={"version": 1})
        backend.heartbeat("alice", metadata=None)

        row = backend.user_status("alice")
        assert row is not None
        assert row.metadata is None
        assert backend.users()[0].metadata is None

    def test_heartbeat_empty_metadata_stays_an_empty_map(self, backend: Presenceable) -> None:
        backend.heartbeat("alice", metadata={"version": 1})
        backend.heartbeat("alice", metadata={})

        row = backend.user_status("alice")
        assert row is not None
        assert row.metadata == {}
        assert backend.users()[0].metadata == {}

    def test_heartbeat_updates_last_seen(self, backend: Presenceable) -> None:
        backend.heartbeat("alice")
        first = backend.user_status("alice")
        time.sleep(0.05)
        backend.heartbeat("alice")
        second = backend.user_status("alice")

        assert first is not None
        assert second is not None
        assert second.last_seen > first.last_seen

    def test_users_reports_online_then_offline(self, backend: Presenceable) -> None:
        backend.heartbeat("alice")

        online = backend.users(timeout_seconds=3600)
        assert len(online) == 1
        assert online[0].status == "online"

        offline = backend.users(timeout_seconds=0)
        assert len(offline) == 1
        assert offline[0].status == "offline"

    def test_empty_session_is_the_user_level_row(self, backend: Presenceable) -> None:
        backend.heartbeat("alice", metadata={"level": "user"}, session_id="")

        row = backend.user_status("alice", session_id="")
        assert row is not None
        assert row.session_id == ""
        assert row.metadata == {"level": "user"}

        rows = backend.users()
        assert len(rows) == 1
        assert rows[0].session_id == ""

    def test_rows_are_isolated_by_session(self, backend: Presenceable) -> None:
        backend.heartbeat("alice", metadata={"level": "s1"}, session_id="s1")
        backend.heartbeat("alice", metadata={"level": "s2"}, session_id="s2")
        backend.heartbeat("bob", metadata={"level": "b1"}, session_id="s1")

        assert {(row.user_id, row.session_id) for row in backend.users()} == {
            ("alice", "s1"),
            ("alice", "s2"),
            ("bob", "s1"),
        }
        alice_s1 = backend.user_status("alice", session_id="s1")
        alice_s2 = backend.user_status("alice", session_id="s2")
        bob_s1 = backend.user_status("bob", session_id="s1")
        assert alice_s1 is not None
        assert alice_s2 is not None
        assert bob_s1 is not None
        assert alice_s1.metadata == {"level": "s1"}
        assert alice_s2.metadata == {"level": "s2"}
        assert bob_s1.metadata == {"level": "b1"}

    def test_session_lookup_is_exact(self, backend: Presenceable) -> None:
        backend.heartbeat("alice", metadata={"level": "s1"}, session_id="s1")
        backend.heartbeat("alice", metadata={"level": "s2"}, session_id="s2")

        row = backend.user_status("alice", session_id="s1")
        assert row is not None
        assert row.session_id == "s1"
        assert row.metadata == {"level": "s1"}
        assert backend.user_status("alice", session_id="missing") is None
        assert backend.user_status("alice", session_id="") is None

    def test_lookup_without_session_prefers_the_user_level_row(self, backend: Presenceable) -> None:
        backend.heartbeat("alice", metadata={"level": "user"})
        time.sleep(0.02)
        backend.heartbeat("alice", metadata={"level": "session"}, session_id="s1")

        row = backend.user_status("alice")
        assert row is not None
        assert row.session_id == ""
        assert row.metadata == {"level": "user"}

    def test_lookup_without_session_falls_back_to_the_newest_session(
        self, backend: Presenceable
    ) -> None:
        backend.heartbeat("alice", metadata={"level": "old"}, session_id="s1")
        time.sleep(0.02)
        backend.heartbeat("alice", metadata={"level": "new"}, session_id="s2")

        row = backend.user_status("alice")
        assert row is not None
        assert row.session_id == "s2"
        assert row.metadata == {"level": "new"}

    def test_same_session_heartbeat_upserts_one_row(self, backend: Presenceable) -> None:
        backend.heartbeat("alice", metadata={"version": 1}, session_id="s1")
        backend.heartbeat("alice", metadata={"version": 2}, session_id="s1")

        rows = [row for row in backend.users() if row.user_id == "alice"]
        assert len(rows) == 1
        assert rows[0].session_id == "s1"
        assert rows[0].metadata == {"version": 2}

    def test_metadata_survives_another_sessions_heartbeat(self, backend: Presenceable) -> None:
        backend.heartbeat("alice", metadata={"level": "user"})
        backend.heartbeat("alice", metadata={"level": "s1"}, session_id="s1")
        backend.heartbeat("alice", metadata={"level": "s2"}, session_id="s2")

        user_row = backend.user_status("alice", session_id="")
        s1_row = backend.user_status("alice", session_id="s1")
        assert user_row is not None
        assert s1_row is not None
        assert user_row.metadata == {"level": "user"}
        assert s1_row.metadata == {"level": "s1"}

    def test_delete_presence_removes_every_row_of_one_user(self, backend: Presenceable) -> None:
        backend.heartbeat("alice", metadata={"level": "user"})
        backend.heartbeat("alice", metadata={"level": "s1"}, session_id="s1")
        backend.heartbeat("alice", metadata={"level": "s2"}, session_id="s2")
        backend.heartbeat("bob", metadata={"level": "user"})
        backend.heartbeat("bob", metadata={"level": "s1"}, session_id="s1")

        assert backend.delete_presence("alice") == 3

        assert all(row.user_id != "alice" for row in backend.users())
        assert backend.user_status("alice") is None
        assert backend.user_status("alice", session_id="s1") is None

        bob_rows = [row for row in backend.users() if row.user_id == "bob"]
        assert sorted(row.session_id for row in bob_rows) == ["", "s1"]
        assert backend.user_status("bob") is not None
        assert backend.user_status("bob", session_id="s1") is not None

    def test_delete_presence_is_idempotent(self, backend: Presenceable) -> None:
        backend.heartbeat("alice")
        backend.heartbeat("alice", session_id="s1")

        assert backend.delete_presence("alice") == 2
        assert backend.delete_presence("alice") == 0
        assert backend.delete_presence("unknown") == 0


class TestLocalPresenceConformance(_PresenceConformance):
    """The shared contract across the locally hosted backends."""


def _skip_if_nats_unreachable(url: str) -> None:
    """Skip when no NATS server accepts TCP connections at *url*."""
    parsed = urllib.parse.urlparse(url)
    host = parsed.hostname or "localhost"
    port = parsed.port or 4222
    try:
        with socket.create_connection((host, port), timeout=2):
            pass
    except OSError:
        pytest.skip(f"NATS server not available at {url}")


@pytest.mark.skipif(not os.environ.get("NATS_URL"), reason="NATS_URL not set")
class TestNatsPresenceConformance(_PresenceConformance):
    """The shared contract where NATS holds presence in process memory."""

    @pytest.fixture
    def backend(self) -> Iterator[Presenceable]:
        """Yield a connected NATS backend with a disposable stream."""
        url = os.environ["NATS_URL"]
        pytest.importorskip("nats", exc_type=ImportError)
        try:
            from mansio.backends.nats import NATSBackend
        except ImportError:
            pytest.skip("nats-py not installed")
        _skip_if_nats_unreachable(url)
        suffix = uuid.uuid4().hex[:12]
        stream_name = f"MANSIO_PRESENCE_CONF_{suffix}"
        instance = NATSBackend(
            url=url,
            stream_name=stream_name,
            subject_prefix=f"mansio_presence_conf_{suffix}",
            storage="memory",
        )
        instance.connect()
        try:
            yield instance
        finally:
            try:

                async def _delete_stream_resources() -> None:
                    if instance._js is None:
                        return
                    with contextlib.suppress(Exception):
                        await instance._js.delete_stream(stream_name)
                    with contextlib.suppress(Exception):
                        await instance._js.delete_key_value(f"{stream_name}-queue-state")

                instance._run_async(_delete_stream_resources())
            finally:
                instance.close()
