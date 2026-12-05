"""Phase 3: the one-shot legacy cursor import and the closed legacy channels."""

from __future__ import annotations

import json

import pytest
from mansio.authz import ChannelAuthorizer
from mansio.backends import MaildirBackend, MemoryBackend, SQLiteBackend
from mansio.bus import Bus
from mansio.operations import OperationContext
from mansio.operations.cursors import get, import_legacy_cursors, put
from mansio.principal import Principal
from mansio_core.contracts import CursorGetRequest, CursorPutRequest

A1, A2, A3 = "01a2-0001", "01a2-0002", "01a2-0003"
ALICE = Principal.user("alice")


@pytest.fixture(params=["memory", "sqlite"])
def bus(request, tmp_path):
    backend = (
        MemoryBackend() if request.param == "memory" else SQLiteBackend(str(tmp_path / "i.db"))
    )
    b = Bus(backend=backend)
    yield b
    b.close()


def _snapshot(bus: Bus, channel: str, cursors: dict[str, str], msg_type="cursor_snapshot") -> None:
    bus.publish(channel, "alice", msg_type, json.dumps(cursors))


def _ctx(bus: Bus, session_id: str | None = None) -> OperationContext:
    return OperationContext(
        bus=bus,
        authz=ChannelAuthorizer(bus),
        token_store=None,
        allow_unauthenticated=False,
        session_id=session_id,
    )


class TestImport:
    def test_user_and_session_snapshots_land_in_their_rows(self, bus) -> None:
        _snapshot(bus, "_system:cursors:alice", {"general": A1})
        _snapshot(bus, "_system:cursors:alice:s1", {"general": A2})
        _snapshot(bus, "_system:cursors:bob", {"dev": A3})

        assert import_legacy_cursors(bus) == 3

        assert bus.get_cursors("alice", "") == {"general": A1}
        assert bus.get_cursors("alice", "s1") == {"general": A2}
        assert bus.get_cursors("bob", "") == {"dev": A3}

    def test_it_is_idempotent(self, bus) -> None:
        _snapshot(bus, "_system:cursors:alice", {"general": A2})
        import_legacy_cursors(bus)
        import_legacy_cursors(bus)
        assert bus.get_cursors("alice", "") == {"general": A2}

    def test_it_never_lowers_a_table_position(self, bus) -> None:
        bus.put_cursors("alice", "", {"general": A3, "dev": A1})
        _snapshot(bus, "_system:cursors:alice", {"general": A1, "dev": A2, "legacy-only": A2})

        import_legacy_cursors(bus)

        assert bus.get_cursors("alice", "") == {"general": A3, "dev": A2, "legacy-only": A2}

    def test_it_uses_the_newest_snapshot_and_skips_unreadable_ones(self) -> None:
        # No compaction, so a stray message and the snapshots coexist.
        bus = Bus(backend=MemoryBackend(), compaction_policy=lambda _backend, _channel: None)
        _snapshot(bus, "_system:cursors:alice", {"general": A1})
        _snapshot(bus, "_system:cursors:alice", {"general": A2})
        bus.publish("_system:cursors:alice", "alice", "chat", "stray")
        bus.publish("_system:cursors:bob", "bob", "cursor_snapshot", "not json")
        bus.publish("_system:cursors:carol", "carol", "chat", "only a stray")

        assert import_legacy_cursors(bus) == 1
        assert bus.get_cursors("alice", "") == {"general": A2}
        assert bus.get_cursors("bob", "") == {}

    def test_it_skips_channels_that_do_not_parse(self, bus) -> None:
        _snapshot(bus, "_system:cursors:Bad Name", {"general": A1})
        _snapshot(bus, "_system:cursors:alice:bad session", {"general": A1})
        assert import_legacy_cursors(bus) == 0

    def test_legacy_channels_and_messages_are_left_in_place(self, bus) -> None:
        _snapshot(bus, "_system:cursors:alice", {"general": A1})
        import_legacy_cursors(bus)
        assert "_system:cursors:alice" in bus.channels()
        assert len(bus.query("_system:cursors:alice", limit=10)) == 1

    def test_imported_positions_are_served_and_legacy_is_not_read(self, bus) -> None:
        _snapshot(bus, "_system:cursors:alice", {"general": A1})
        import_legacy_cursors(bus)
        _snapshot(bus, "_system:cursors:alice", {"general": A3, "late": A3})
        assert get(_ctx(bus), ALICE, CursorGetRequest()) == {"general": A1}
        merged = put(_ctx(bus), ALICE, CursorPutRequest(cursors={"general": A2}))
        assert merged == {"general": A2}

    def test_session_row_is_filled_from_the_imported_user_row(self, bus) -> None:
        _snapshot(bus, "_system:cursors:alice", {"general": A2})
        import_legacy_cursors(bus)
        assert get(_ctx(bus, "s9"), ALICE, CursorGetRequest()) == {"general": A2}


def test_a_backend_without_a_table_is_untouched_and_keeps_legacy_reads(tmp_path) -> None:
    bus = Bus(backend=MaildirBackend(str(tmp_path / "maildir")))
    try:
        _snapshot(bus, "_system:cursors:alice", {"general": A1})
        assert import_legacy_cursors(bus) == 0
        assert get(_ctx(bus), ALICE, CursorGetRequest()) == {"general": A1}
        assert put(_ctx(bus), ALICE, CursorPutRequest(cursors={"general": A2})) == {"general": A2}
        assert json.loads(
            bus.query("_system:cursors:alice", limit=1, order="newest")[0].payload
        ) == {"general": A2}
    finally:
        bus.close()


class TestClosedChannels:
    def test_scoped_writes_are_denied_but_the_server_mirror_still_works(self, bus) -> None:
        policy = ChannelAuthorizer(bus)
        assert not policy.can_publish("alice", "_system:cursors:alice")
        assert not policy.can_publish("alice", "_system:cursors:alice:s1", session_id="s1")
        # Rollback mirror: the operation publishes directly, past authorization.
        from mansio.settings import RuntimeSettings, SettingsStore

        settings = RuntimeSettings(SettingsStore("/nonexistent-dir-unused/s.json"))
        settings.store._values["legacy_cursor_mirror"] = True
        ctx = _ctx(bus)
        ctx = OperationContext(
            bus=bus,
            authz=ctx.authz,
            token_store=None,
            allow_unauthenticated=False,
            settings=settings,
        )
        put(ctx, ALICE, CursorPutRequest(cursors={"general": A1}))
        assert bus.query("_system:cursors:alice", limit=1)
