"""Subscription use cases: owner gate, authz, and idempotent create."""

from __future__ import annotations

import pytest
from mansio.authz import ChannelAuthorizer
from mansio.backends import MemoryBackend
from mansio.bus import Bus
from mansio.operations import OperationContext, OperationError
from mansio.operations.subscriptions import advance, create, delete, get, list
from mansio.principal import Principal
from mansio_core.contracts import (
    SubscriptionAdvanceRequest,
    SubscriptionCreateRequest,
    SubscriptionListRequest,
)
from mansio_core.types import ChannelMeta

A1, A2 = "01a2-0001", "01a2-0002"


def _ctx(bus: Bus, *, allow_unauthenticated: bool = False, session_id: str | None = None):
    return OperationContext(
        bus=bus,
        authz=ChannelAuthorizer(bus),
        token_store=None,
        allow_unauthenticated=allow_unauthenticated,
        session_id=session_id,
    )


def _bus() -> Bus:
    return Bus(backend=MemoryBackend())


class TestOwnerGate:
    def test_scoped_user_addresses_only_itself(self) -> None:
        ctx = _ctx(_bus())
        principal = Principal.user("alice")
        sub = create(ctx, principal, SubscriptionCreateRequest(stream="general"))
        assert sub.user_id == "alice"

        with pytest.raises(OperationError) as exc:
            create(ctx, principal, SubscriptionCreateRequest(stream="general", user_id="bob"))
        assert exc.value.kind == "forbidden"

    def test_no_auth_requires_the_override_and_a_user(self) -> None:
        ctx = _ctx(_bus(), allow_unauthenticated=False)
        with pytest.raises(OperationError) as exc:
            list(ctx, Principal.no_auth(), SubscriptionListRequest(user_id="alice"))
        assert exc.value.kind == "forbidden"

        ctx = _ctx(_bus(), allow_unauthenticated=True)
        assert list(ctx, Principal.no_auth(), SubscriptionListRequest(user_id="alice")) == []
        with pytest.raises(OperationError) as exc:
            list(ctx, Principal.no_auth(), SubscriptionListRequest())
        assert exc.value.kind == "bad_request"

    @pytest.mark.parametrize("principal", [Principal.supertoken(), Principal.admin()])
    def test_privileged_kinds_may_name_a_user(self, principal: Principal) -> None:
        ctx = _ctx(_bus())
        assert list(ctx, principal, SubscriptionListRequest(user_id="alice")) == []


class TestCreate:
    def test_create_is_idempotent(self) -> None:
        ctx = _ctx(_bus(), session_id="s1")
        principal = Principal.user("alice")
        first = create(ctx, principal, SubscriptionCreateRequest(stream="general"))
        again = create(ctx, principal, SubscriptionCreateRequest(stream="general"))
        assert first.id == again.id
        assert first.session_id == "s1"

    def test_create_requires_read_access(self) -> None:
        bus = _bus()
        bus.create_channel(
            ChannelMeta(
                name="secret",
                owner="alice",
                visibility="private",
                created_at="2026-01-01T00:00:00+00:00",
            )
        )
        ctx = _ctx(bus)
        with pytest.raises(OperationError) as exc:
            create(ctx, Principal.user("bob"), SubscriptionCreateRequest(stream="secret"))
        assert exc.value.kind == "forbidden"

    def test_record_stream_owner_may_subscribe(self) -> None:
        bus = _bus()
        bus.create_channel(
            ChannelMeta(
                name="notes",
                owner="alice",
                visibility="public",
                created_at="2026-01-01T00:00:00+00:00",
                type="record",
            )
        )
        ctx = _ctx(bus)
        sub = create(ctx, Principal.user("alice"), SubscriptionCreateRequest(stream="notes"))
        assert sub.stream == "notes"
        with pytest.raises(OperationError) as exc:
            create(ctx, Principal.user("bob"), SubscriptionCreateRequest(stream="notes"))
        assert exc.value.kind == "forbidden"


class TestAdvanceDelete:
    def test_advance_is_forward_only_and_owner_scoped(self) -> None:
        ctx = _ctx(_bus(), session_id="s1")
        principal = Principal.user("alice")
        sub = create(ctx, principal, SubscriptionCreateRequest(stream="general"))
        moved = advance(ctx, principal, sub.id, SubscriptionAdvanceRequest(cursor=A2))
        assert moved.cursor == A2
        back = advance(ctx, principal, sub.id, SubscriptionAdvanceRequest(cursor=A1))
        assert back.cursor == A2

        with pytest.raises(OperationError) as exc:
            advance(ctx, Principal.user("bob"), sub.id, SubscriptionAdvanceRequest(cursor=A1))
        assert exc.value.kind == "not_found"

    def test_get_and_delete_are_owner_scoped(self) -> None:
        ctx = _ctx(_bus(), session_id="s1")
        principal = Principal.user("alice")
        sub = create(ctx, principal, SubscriptionCreateRequest(stream="general"))
        assert get(ctx, principal, sub.id).id == sub.id
        with pytest.raises(OperationError) as exc:
            get(ctx, Principal.user("bob"), sub.id)
        assert exc.value.kind == "not_found"

        assert delete(ctx, principal, sub.id) is True
        with pytest.raises(OperationError) as exc:
            delete(ctx, principal, sub.id)
        assert exc.value.kind == "not_found"


class TestListSessions:
    def test_a_session_lists_its_own_rows(self) -> None:
        bus = _bus()
        alice = Principal.user("alice")
        create(_ctx(bus, session_id="s1"), alice, SubscriptionCreateRequest(stream="general"))
        create(_ctx(bus, session_id="s2"), alice, SubscriptionCreateRequest(stream="dev"))

        assert [
            s.stream for s in list(_ctx(bus, session_id="s1"), alice, SubscriptionListRequest())
        ] == ["general"]
        assert {s.stream for s in list(_ctx(bus), alice, SubscriptionListRequest())} == {
            "general",
            "dev",
        }
