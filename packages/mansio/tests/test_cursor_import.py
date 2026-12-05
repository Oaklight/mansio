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
        # A trailing colon is malformed, not the user-level row.
        _snapshot(bus, "_system:cursors:alice:", {"general": A1})
        assert import_legacy_cursors(bus) == 0
        assert bus.get_cursors("alice", "") == {}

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


class _OldestFirstBus:
    """Wrap a Bus whose query ignores ``order="newest"`` (a capability gap)."""

    supports_newest_order = False

    def __init__(self, bus: Bus) -> None:
        self._bus = bus

    def query(self, channel, *, limit=100, order="newest", **kwargs):
        return self._bus.query(channel, limit=limit, order="oldest", **kwargs)

    def __getattr__(self, name):
        return getattr(self._bus, name)


class TestSnapshotSelection:
    """The import uses the same snapshot reader as master's cursor fix (#494)."""

    def _uncompacted(self) -> Bus:
        return Bus(backend=MemoryBackend(), compaction_policy=lambda _backend, _channel: None)

    def test_a_backend_that_ignores_newest_still_imports_the_max(self) -> None:
        bus = self._uncompacted()
        _snapshot(bus, "_system:cursors:alice", {"general": A1})
        _snapshot(bus, "_system:cursors:alice", {"general": A3, "dev": A2})
        assert import_legacy_cursors(_OldestFirstBus(bus)) == 1  # type: ignore[arg-type]
        assert bus.get_cursors("alice", "") == {"general": A3, "dev": A2}

    def test_a_malformed_newest_snapshot_does_not_abort_the_merge(self) -> None:
        bus = self._uncompacted()
        _snapshot(bus, "_system:cursors:alice", {"general": A2})
        bus.publish("_system:cursors:alice", "alice", "cursor_snapshot", "not json")
        bus.publish("_system:cursors:alice", "alice", "cursor_snapshot", json.dumps(["x"]))
        assert import_legacy_cursors(_OldestFirstBus(bus)) == 1  # type: ignore[arg-type]
        assert bus.get_cursors("alice", "") == {"general": A2}


class TestStartup:
    def test_a_failing_import_is_logged_and_does_not_stop_the_server(self, bus) -> None:
        from mansio.cli import _import_legacy_cursors

        class _Log:
            def __init__(self) -> None:
                self.errors: list[str] = []

            def error(self, message, **_kw) -> None:
                self.errors.append(message)

            def info(self, *_a, **_kw) -> None:
                pass

        def boom() -> list[str]:
            raise RuntimeError("backend down")

        bus.channels = boom  # type: ignore[method-assign]
        log = _Log()
        _import_legacy_cursors(bus, log)
        assert log.errors == ["Legacy cursor import failed; serving without it"]

    def test_serve_runs_the_import_right_after_the_bus_is_created(self, monkeypatch) -> None:
        import types

        from mansio import cli

        calls: list[str] = []
        sentinel_bus = object()

        class _Stop(Exception):
            pass

        def stop(*_a, **_kw):
            raise _Stop

        monkeypatch.setattr(cli, "_check_network_exposure", lambda *a, **k: None)
        monkeypatch.setattr(cli, "_resolve_admin_auth", lambda *a, **k: ("127.0.0.1", None))
        monkeypatch.setattr(
            cli,
            "_create_runtime_settings",
            lambda *a, **k: types.SimpleNamespace(apply=lambda: None),
        )
        monkeypatch.setattr(cli, "_create_bus", lambda *a, **k: sentinel_bus)
        monkeypatch.setattr(
            cli,
            "_import_legacy_cursors",
            lambda b, _log: calls.append(f"import:{b is sentinel_bus}"),
        )
        monkeypatch.setattr(cli, "_create_token_store", stop)

        args = types.SimpleNamespace(log_level="INFO")
        with pytest.raises(_Stop):
            cli._cmd_serve(args)  # type: ignore[arg-type]
        assert calls == ["import:True"]


def test_a_crash_during_deprovision_cannot_resurrect_positions(tmp_path) -> None:
    """Legacy channels go before the table rows, so a restart import finds nothing."""
    from mansio.operations import admin as admin_ops
    from mansio.token_store import TokenStore
    from mansio_core.contracts.admin import DeprovisionRequest

    bus = Bus(backend=MemoryBackend())
    store = TokenStore(str(tmp_path / "tokens.db"))
    store.create_token("alice", "alice", account_id="acct")
    bus.put_cursors("alice", "", {"general": A2})
    _snapshot(bus, "_system:cursors:alice", {"general": A2})
    ctx = OperationContext(
        bus=bus, authz=ChannelAuthorizer(bus), token_store=store, allow_unauthenticated=False
    )

    def crash(*_a, **_k):
        raise RuntimeError("crash before the table rows are deleted")

    bus.delete_cursors = crash  # type: ignore[method-assign]
    with pytest.raises(RuntimeError):
        admin_ops.deprovision(ctx, Principal.admin(), DeprovisionRequest("alice"))

    assert "_system:cursors:alice" not in bus.channels()
    del bus.delete_cursors  # restore the real method, as after a restart
    assert import_legacy_cursors(bus) == 0
    bus.close()
