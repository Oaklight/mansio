"""Cursor use cases: the owner rule and the legacy snapshot read."""

from __future__ import annotations

import json

import pytest
from mansio.authz import ChannelAuthorizer
from mansio.backends import MemoryBackend
from mansio.bus import Bus
from mansio.operations import OperationContext, OperationError
from mansio.operations.cursors import get, import_legacy_cursors, put
from mansio.principal import Principal
from mansio_core.contracts import CursorGetRequest, CursorPutRequest

A1, A2, A3 = "01a2-0001", "01a2-0002", "01a2-0003"


def _bus() -> Bus:
    # No compaction policy: the legacy channel keeps every message the test
    # publishes, so a stray message and a snapshot can sit side by side.
    return Bus(backend=MemoryBackend(), compaction_policy=lambda _backend, _channel: None)


def _ctx(bus: Bus, *, allow_unauthenticated: bool = False, session_id: str | None = None):
    return OperationContext(
        bus=bus,
        authz=ChannelAuthorizer(bus),
        token_store=None,
        allow_unauthenticated=allow_unauthenticated,
        session_id=session_id,
    )


def _snapshot(bus: Bus, channel: str, cursors: dict[str, str]) -> None:
    bus.publish(channel, "alice", "cursor_snapshot", json.dumps(cursors))


def _stray(bus: Bus, channel: str) -> None:
    bus.publish(channel, "alice", "chat", "not a snapshot")


def _malformed_snapshot(bus: Bus, channel: str) -> None:
    bus.publish(channel, "alice", "cursor_snapshot", "not json")


class _OldestFirstBus:
    """Proxy that forces every query to oldest-first."""

    cursors_supported = False
    supports_newest_order = False

    def __init__(self) -> None:
        self.inner = _bus()

    def publish(self, *args, **kwargs):
        return self.inner.publish(*args, **kwargs)

    def query(self, channel, **kwargs):
        kwargs["order"] = "oldest"
        return self.inner.query(channel, **kwargs)


class TestNoAuthOwner:
    def test_no_auth_without_the_override_is_forbidden(self) -> None:
        ctx = _ctx(_bus(), allow_unauthenticated=False)
        with pytest.raises(OperationError) as exc:
            get(ctx, Principal.no_auth(), CursorGetRequest(user_id="alice"))
        assert exc.value.kind == "forbidden"
        with pytest.raises(OperationError) as exc:
            put(
                ctx, Principal.no_auth(), CursorPutRequest(cursors={"general": A1}, user_id="alice")
            )
        assert exc.value.kind == "forbidden"

    def test_no_auth_with_the_override_names_the_owner(self) -> None:
        bus = _bus()
        ctx = _ctx(bus, allow_unauthenticated=True)
        merged = put(
            ctx, Principal.no_auth(), CursorPutRequest(cursors={"general": A2}, user_id="alice")
        )
        assert merged == {"general": A2}
        assert get(ctx, Principal.no_auth(), CursorGetRequest(user_id="alice")) == merged

    def test_no_auth_with_the_override_still_must_name_a_user(self) -> None:
        ctx = _ctx(_bus(), allow_unauthenticated=True)
        with pytest.raises(OperationError) as exc:
            get(ctx, Principal.no_auth(), CursorGetRequest())
        assert exc.value.kind == "bad_request"

    @pytest.mark.parametrize("principal", [Principal.supertoken(), Principal.admin()])
    def test_other_privileged_kinds_do_not_need_the_override(self, principal) -> None:
        ctx = _ctx(_bus(), allow_unauthenticated=False)
        assert get(ctx, principal, CursorGetRequest(user_id="alice")) == {}

    def test_a_scoped_user_is_unaffected_by_the_override_flag(self) -> None:
        ctx = _ctx(_bus(), allow_unauthenticated=False)
        assert get(ctx, Principal.user("alice"), CursorGetRequest()) == {}


class TestLegacySnapshotImport:
    """Shape tolerance of the legacy snapshot, now seen through the startup import."""

    CHANNEL = "_system:cursors:alice"

    def test_a_newer_stray_message_does_not_hide_the_snapshot(self) -> None:
        bus = _bus()
        _snapshot(bus, self.CHANNEL, {"general": A2})
        _stray(bus, self.CHANNEL)
        import_legacy_cursors(bus)
        assert get(_ctx(bus), Principal.user("alice"), CursorGetRequest()) == {"general": A2}

    def test_an_older_stray_message_does_not_matter(self) -> None:
        bus = _bus()
        _stray(bus, self.CHANNEL)
        _snapshot(bus, self.CHANNEL, {"general": A2})
        import_legacy_cursors(bus)
        assert get(_ctx(bus), Principal.user("alice"), CursorGetRequest()) == {"general": A2}

    def test_the_newest_snapshot_wins_among_several(self) -> None:
        bus = _bus()
        _snapshot(bus, self.CHANNEL, {"general": A1})
        _snapshot(bus, self.CHANNEL, {"general": A3})
        _stray(bus, self.CHANNEL)
        import_legacy_cursors(bus)
        assert get(_ctx(bus), Principal.user("alice"), CursorGetRequest()) == {"general": A3}

    def test_a_backend_that_ignores_newest_still_returns_the_max(self) -> None:
        bus = _OldestFirstBus()
        _snapshot(bus, self.CHANNEL, {"general": A1, "dev": A2})
        _snapshot(bus, self.CHANNEL, {"general": A3})
        assert get(_ctx(bus), Principal.user("alice"), CursorGetRequest()) == {
            "general": A3,
            "dev": A2,
        }

    def test_a_malformed_snapshot_does_not_abort_the_merge(self) -> None:
        bus = _OldestFirstBus()
        _snapshot(bus, self.CHANNEL, {"general": A1})
        _malformed_snapshot(bus, self.CHANNEL)
        _snapshot(bus, self.CHANNEL, {"general": A3})
        assert get(_ctx(bus), Principal.user("alice"), CursorGetRequest()) == {"general": A3}

    def test_put_is_not_confused_by_a_stray_message(self) -> None:
        bus = _bus()
        _snapshot(bus, self.CHANNEL, {"old": A1})
        _stray(bus, self.CHANNEL)
        import_legacy_cursors(bus)
        merged = put(_ctx(bus), Principal.user("alice"), CursorPutRequest(cursors={"general": A2}))
        assert merged == {"old": A1, "general": A2}

    def test_only_strays_read_as_empty(self) -> None:
        bus = _bus()
        _stray(bus, self.CHANNEL)
        assert import_legacy_cursors(bus) == 0
        assert get(_ctx(bus), Principal.user("alice"), CursorGetRequest()) == {}

    def test_a_session_channel_is_read_the_same_way(self) -> None:
        bus = _bus()
        _snapshot(bus, f"{self.CHANNEL}:s1", {"general": A2})
        _stray(bus, f"{self.CHANNEL}:s1")
        import_legacy_cursors(bus)
        ctx = _ctx(bus, session_id="s1")
        assert get(ctx, Principal.user("alice"), CursorGetRequest()) == {"general": A2}
