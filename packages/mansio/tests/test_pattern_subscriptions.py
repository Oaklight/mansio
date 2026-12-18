"""Pattern subscriptions and registry-based stream discovery (#556)."""

from __future__ import annotations

import http.client
import json
import sqlite3
import threading
import time
import urllib.parse
from collections.abc import Iterator

import pytest
from mansio import MansioServer
from mansio.adapters.http import HttpAdapter
from mansio.authz import ChannelAuthorizer
from mansio.backends import MemoryBackend, SQLiteBackend
from mansio.backends.maildir import MaildirBackend
from mansio.bus import Bus
from mansio.operations import OperationContext, OperationError, admin
from mansio.operations.channels import create_channel, list_streams
from mansio.operations.namespaces import create_namespace
from mansio.operations.subscriptions import (
    advance,
    create,
    delete,
    list_subscriptions,
    poll,
    unread,
)
from mansio.principal import Principal
from mansio.token_store import TokenStore
from mansio_core.contracts import (
    ChannelCreateRequest,
    NamespaceCreateRequest,
    StreamsRequest,
    SubscriptionAdvanceRequest,
    SubscriptionCreateRequest,
    SubscriptionListRequest,
    SubscriptionPollRequest,
    SubscriptionUnreadRequest,
)
from mansio_core.types import ACLEntry, RetentionPolicy


@pytest.fixture(params=("memory", "sqlite"))
def bus(request: pytest.FixtureRequest, tmp_path) -> Iterator[Bus]:
    backend = (
        MemoryBackend()
        if request.param == "memory"
        else SQLiteBackend(str(tmp_path / "patterns.db"))
    )
    resolved = Bus(backend=backend)
    try:
        yield resolved
    finally:
        resolved.close()


def _ctx(bus: Bus, *, session_id: str | None = None) -> OperationContext:
    return OperationContext(
        bus=bus,
        authz=ChannelAuthorizer(bus),
        token_store=None,
        allow_unauthenticated=False,
        session_id=session_id,
    )


def _project(bus: Bus, name: str = "team", owner: str = "alice") -> str:
    result = create_namespace(
        _ctx(bus),
        Principal.user(owner),
        NamespaceCreateRequest(template="project", name=name),
    ).namespace
    return result.name


def _grant_stream(bus: Bus, channel: str, user_id: str, permission: str = "read") -> None:
    bus.add_acl_entry(
        ACLEntry(
            channel=channel,
            user_id=user_id,
            permission=permission,
            granted_at="2026-01-01T00:00:00+00:00",
            granted_by="alice",
        )
    )


def _poll(
    ctx: OperationContext,
    principal: Principal,
    sub_id: str,
    limit: int = 100,
):
    return poll(ctx, principal, sub_id, SubscriptionPollRequest(limit=limit))


class TestPatternGrammarAndCreate:
    @pytest.mark.parametrize(
        "selector",
        [
            "project:team",
            "project:team/",
            "project:team/a/b",
            "project:/x",
            "project:team/**",
            "project:team/foo*",
            "project:tea*/*",
            "ns:team/*",
            "project:team/*/*",
            "project:/*",
            "dm:alice:bob/*",
            "broadcast:news/*",
            "_system:agents/*",
            "self:*/*",
            "tenant:*/*",
        ],
    )
    def test_invalid_selectors_are_rejected(self, bus: Bus, selector: str) -> None:
        ctx = _ctx(bus)
        with pytest.raises(OperationError) as exc:
            create(
                ctx,
                Principal.user("alice"),
                SubscriptionCreateRequest(stream=selector),
            )
        assert exc.value.kind == "bad_request"

    def test_pattern_requires_pull_mode(self, bus: Bus) -> None:
        _project(bus)
        ctx = _ctx(bus)
        for mode in ("queue", "stream"):
            with pytest.raises(OperationError) as exc:
                create(
                    ctx,
                    Principal.user("alice"),
                    SubscriptionCreateRequest(stream="project:team/*", mode=mode),
                )
            assert exc.value.kind == "bad_request"

    def test_valid_patterns_store_the_pattern_and_empty_scalar_cursor(self, bus: Bus) -> None:
        _project(bus)
        ctx = _ctx(bus)
        sub = create(
            ctx,
            Principal.user("alice"),
            SubscriptionCreateRequest(stream="project:team/*"),
        )
        assert sub.stream == "project:team/*"
        assert sub.mode == "pull"
        assert sub.cursor == ""
        # No child subscription rows are materialized.
        assert [
            row.id
            for row in list_subscriptions(ctx, Principal.user("alice"), SubscriptionListRequest())
        ] == [sub.id]

    def test_self_pattern_only_matches_the_caller(self, bus: Bus) -> None:
        ctx = _ctx(bus)
        alice = Principal.user("alice")
        create_namespace(ctx, alice, NamespaceCreateRequest(template="self"))
        sub = create(ctx, alice, SubscriptionCreateRequest(stream="self:alice/*"))
        assert sub.stream == "self:alice/*"

        with pytest.raises(OperationError) as exc:
            create(ctx, Principal.user("bob"), SubscriptionCreateRequest(stream="self:alice/*"))
        assert exc.value.kind == "forbidden"

    def test_tenant_pattern_checks_the_resolved_account(self, bus: Bus) -> None:
        ctx = _ctx(bus)
        alice = Principal.user("alice", account_id="acme")
        create_namespace(ctx, alice, NamespaceCreateRequest(template="tenant"))
        assert (
            create(ctx, alice, SubscriptionCreateRequest(stream="tenant:acme/*")).stream
            == "tenant:acme/*"
        )

        with pytest.raises(OperationError) as exc:
            create(
                ctx,
                Principal.user("bob", account_id="other"),
                SubscriptionCreateRequest(stream="tenant:acme/*"),
            )
        assert exc.value.kind == "forbidden"

    def test_self_and_tenant_patterns_are_not_granted_to_privileged_principals(
        self, bus: Bus
    ) -> None:
        ctx = _ctx(bus)
        for selector in ("self:alice/*", "tenant:acme/*"):
            with pytest.raises(OperationError) as exc:
                create(
                    ctx,
                    Principal.supertoken(),
                    SubscriptionCreateRequest(stream=selector, user_id="alice"),
                )
            assert exc.value.kind == "forbidden"

    def test_project_wildcard_expands_only_visible_streams(self, bus: Bus) -> None:
        _project(bus, "team")
        _project(bus, "secret", owner="alice")
        _grant_stream(bus, "project:team/coordination", "bob")
        ctx = _ctx(bus)
        sub = create(
            ctx,
            Principal.user("bob"),
            SubscriptionCreateRequest(stream="project:*/*"),
        )
        bus.publish("project:team/coordination", "alice", "chat", "visible")
        bus.publish("project:secret/coordination", "alice", "chat", "hidden")
        batch = _poll(ctx, Principal.user("bob"), sub.id)
        assert [(message.channel, message.payload) for message in batch.messages] == [
            ("project:team/coordination", "visible")
        ]

    def test_pattern_advance_is_rejected(self, bus: Bus) -> None:
        _project(bus)
        ctx = _ctx(bus)
        sub = create(
            ctx,
            Principal.user("alice"),
            SubscriptionCreateRequest(stream="project:team/*"),
        )
        with pytest.raises(OperationError) as exc:
            advance(
                ctx,
                Principal.user("alice"),
                sub.id,
                SubscriptionAdvanceRequest(cursor="01a2-0001"),
            )
        assert exc.value.kind == "bad_request"


class TestPatternPollingAndCursors:
    def test_poll_merges_streams_deterministically_and_keeps_concrete_names(self, bus: Bus) -> None:
        _project(bus)
        ctx = _ctx(bus)
        sub = create(
            ctx, Principal.user("alice"), SubscriptionCreateRequest(stream="project:team/*")
        )
        bus.publish("project:team/reviews", "bob", "chat", "r1")
        bus.publish("project:team/coordination", "bob", "chat", "c1")
        bus.publish("project:team/tasks", "bob", "chat", "t1")

        batch = _poll(ctx, Principal.user("alice"), sub.id)
        assert {message.channel for message in batch.messages} == {
            "project:team/coordination",
            "project:team/reviews",
            "project:team/tasks",
        }
        assert [message.id for message in batch.messages] == sorted(
            message.id for message in batch.messages
        )
        assert batch.truncated is False
        assert _poll(ctx, Principal.user("alice"), sub.id).messages == []

    def test_newly_matched_stream_starts_from_the_beginning(self, bus: Bus) -> None:
        _project(bus)
        ctx = _ctx(bus)
        sub = create(
            ctx, Principal.user("alice"), SubscriptionCreateRequest(stream="project:team/*")
        )
        bus.publish("project:team/coordination", "bob", "chat", "old")
        assert [m.payload for m in _poll(ctx, Principal.user("alice"), sub.id).messages] == ["old"]

        bus.create_channel("project:team/new", "alice", namespace="project:team")
        bus.publish("project:team/new", "bob", "chat", "new1")
        assert [m.payload for m in _poll(ctx, Principal.user("alice"), sub.id).messages] == ["new1"]

    def test_deleted_stream_cursor_is_removed_so_recreation_starts_again(self, bus: Bus) -> None:
        _project(bus)
        ctx = _ctx(bus)
        sub = create(
            ctx, Principal.user("alice"), SubscriptionCreateRequest(stream="project:team/*")
        )
        channel = "project:team/coordination"
        bus.publish(channel, "bob", "chat", "first")
        assert len(_poll(ctx, Principal.user("alice"), sub.id).messages) == 1
        assert bus.get_subscription_cursors(sub.id).get(channel)

        bus.delete_channel(channel)
        assert channel not in bus.get_subscription_cursors(sub.id)

        bus.create_channel(channel, "alice", namespace="project:team")
        bus.publish(channel, "bob", "chat", "recreated")
        assert [m.payload for m in _poll(ctx, Principal.user("alice"), sub.id).messages] == [
            "recreated"
        ]

    def test_acl_hidden_stream_keeps_its_cursor_and_resumes(self, bus: Bus) -> None:
        _project(bus)
        channel = "project:team/coordination"
        _grant_stream(bus, channel, "bob")
        ctx = _ctx(bus)
        bob = Principal.user("bob")
        sub = create(ctx, bob, SubscriptionCreateRequest(stream="project:team/*"))
        bus.publish(channel, "alice", "chat", "seen")
        assert [m.payload for m in _poll(ctx, bob, sub.id).messages] == ["seen"]
        cursor = bus.get_subscription_cursors(sub.id)[channel]

        bus.remove_acl_entry(channel, "bob")
        bus.publish(channel, "alice", "chat", "hidden")
        assert _poll(ctx, bob, sub.id).messages == []
        # The hidden stream's retained cursor was not advanced or deleted.
        assert bus.get_subscription_cursors(sub.id)[channel] == cursor

        _grant_stream(bus, channel, "bob")
        assert [m.payload for m in _poll(ctx, bob, sub.id).messages] == ["hidden"]

    def test_overlapping_patterns_have_independent_cursors_and_lifecycles(self, bus: Bus) -> None:
        _project(bus)
        ctx = _ctx(bus)
        alice = Principal.user("alice")
        wildcard = create(ctx, alice, SubscriptionCreateRequest(stream="project:*/*"))
        team = create(ctx, alice, SubscriptionCreateRequest(stream="project:team/*"))
        concrete = create(ctx, alice, SubscriptionCreateRequest(stream="project:team/coordination"))
        bus.publish("project:team/coordination", "bob", "chat", "m1")

        assert [m.payload for m in _poll(ctx, alice, wildcard.id).messages] == ["m1"]
        assert [m.payload for m in _poll(ctx, alice, team.id).messages] == ["m1"]
        assert [m.payload for m in _poll(ctx, alice, concrete.id).messages] == ["m1"]
        assert _poll(ctx, alice, wildcard.id).messages == []

        assert delete(ctx, alice, wildcard.id) is True
        assert bus.get_subscription_cursors(wildcard.id) == {}
        remaining = {sub.id for sub in list_subscriptions(ctx, alice, SubscriptionListRequest())}
        assert team.id in remaining
        assert concrete.id in remaining

    def test_filter_advances_scan_cursor_and_excludes_own_by_default(self, bus: Bus) -> None:
        _project(bus)
        ctx = _ctx(bus)
        alice = Principal.user("alice")
        sub = create(
            ctx,
            alice,
            SubscriptionCreateRequest(stream="project:team/*", filter={"kind": "task"}),
        )
        channel = "project:team/coordination"
        bus.publish(channel, "bob", "chat", "not-task", metadata={"kind": "status"})
        bus.publish(channel, "bob", "chat", "task-1", metadata={"kind": "task"})
        bus.publish(channel, "alice", "chat", "own-task", metadata={"kind": "task"})

        batch = _poll(ctx, alice, sub.id)
        assert [m.payload for m in batch.messages] == ["task-1"]
        # The scan cursor advanced over the non-matching row too.
        cursor_id = bus.get_subscription_cursors(sub.id)[channel]
        msgs = bus.query(channel)
        assert cursor_id == msgs[-1].id
        assert _poll(ctx, alice, sub.id).messages == []

        own_sub = create(
            ctx,
            alice,
            SubscriptionCreateRequest(
                stream="project:team/*", filter={"kind": "task", "include_own": True}
            ),
        )
        assert [m.payload for m in _poll(ctx, alice, own_sub.id).messages] == [
            "task-1",
            "own-task",
        ]

    def test_unread_counts_per_stream_without_advancing(self, bus: Bus) -> None:
        _project(bus)
        ctx = _ctx(bus)
        alice = Principal.user("alice")
        sub = create(ctx, alice, SubscriptionCreateRequest(stream="project:team/*"))
        bus.publish("project:team/coordination", "bob", "chat", "a")
        bus.publish("project:team/reviews", "bob", "chat", "b")
        bus.publish("project:team/reviews", "bob", "chat", "c")

        first = unread(ctx, alice, sub.id, SubscriptionUnreadRequest())
        assert first.unread == {
            "project:team/coordination": 1,
            "project:team/reviews": 2,
        }
        assert unread(ctx, alice, sub.id, SubscriptionUnreadRequest()).unread == first.unread
        assert len(_poll(ctx, alice, sub.id).messages) == 3
        assert unread(ctx, alice, sub.id, SubscriptionUnreadRequest()).unread == {}

    def test_truncated_page_reports_and_resumes(self, bus: Bus) -> None:
        _project(bus)
        ctx = _ctx(bus)
        alice = Principal.user("alice")
        sub = create(ctx, alice, SubscriptionCreateRequest(stream="project:team/*"))
        for index in range(5):
            bus.publish("project:team/coordination", "bob", "chat", f"m{index}")
        first = _poll(ctx, alice, sub.id, limit=2)
        assert len(first.messages) == 2
        assert first.truncated is True
        second = _poll(ctx, alice, sub.id, limit=2)
        assert len(second.messages) == 2
        third = _poll(ctx, alice, sub.id, limit=2)
        assert [m.payload for m in third.messages] == ["m4"]
        assert third.truncated is False


class TestPatternCap:
    def test_cap_counts_only_visible_streams_and_never_truncates(self, bus: Bus) -> None:
        _project(bus)
        for index in range(500):
            channel = f"project:team/s{index:03d}"
            bus.create_channel(channel, "alice", namespace="project:team")
            if index < 500:
                _grant_stream(bus, channel, "bob")
        # Add one hidden stream in another namespace; it must not count.
        _project(bus, "secret")
        # 4 template streams are also visible to their owner alice; use bob who
        # has ACLs only on the granted project:team streams.
        ctx = _ctx(bus)
        bob = Principal.user("bob")
        sub = create(ctx, bob, SubscriptionCreateRequest(stream="project:team/*"))
        assert bus.get_subscription_cursors(sub.id) == {}

        # Grant one more stream to bob: now 501 visible streams exceeds the cap.
        extra = "project:team/extra"
        bus.create_channel(extra, "alice", namespace="project:team")
        _grant_stream(bus, extra, "bob")
        bus.publish("project:team/s000", "alice", "chat", "pending")
        before = bus.get_subscription_cursors(sub.id)
        with pytest.raises(OperationError) as exc:
            _poll(ctx, bob, sub.id)
        assert exc.value.kind == "bad_request"
        assert bus.get_subscription_cursors(sub.id) == before

    def test_creation_rejects_more_than_500_visible_streams(self, bus: Bus) -> None:
        _project(bus)
        for index in range(497):
            bus.create_channel(f"project:team/s{index:03d}", "alice", namespace="project:team")
        # 4 template streams + 497 = 501 visible to owner alice.
        with pytest.raises(OperationError) as exc:
            create(
                _ctx(bus),
                Principal.user("alice"),
                SubscriptionCreateRequest(stream="project:team/*"),
            )
        assert exc.value.kind == "bad_request"


class TestStreamRegistry:
    def test_lists_empty_namespace_streams_with_fields(self, bus: Bus) -> None:
        _project(bus)
        ctx = _ctx(bus)
        streams = list_streams(
            ctx, Principal.user("alice"), StreamsRequest(namespace="project:team")
        )
        assert {s.name for s in streams} == {
            "project:team/coordination",
            "project:team/tasks",
            "project:team/reviews",
            "project:team/decisions",
        }
        tasks = next(s for s in streams if s.name == "project:team/tasks")
        assert tasks.namespace == "project:team"
        assert tasks.stream == "tasks"
        assert tasks.type == "queue"
        assert tasks.delivery == "lease"
        assert tasks.access == "policy"
        assert tasks.visibility == "private"
        assert tasks.owner == "alice"
        assert tasks.retention is None
        assert "retention" not in tasks.to_dict()

    def test_type_filter_and_unknown_namespace(self, bus: Bus) -> None:
        _project(bus)
        ctx = _ctx(bus)
        alice = Principal.user("alice")
        queues = list_streams(ctx, alice, StreamsRequest(namespace="project:team", type="queue"))
        assert [s.name for s in queues] == ["project:team/tasks"]
        assert list_streams(ctx, alice, StreamsRequest(namespace="project:missing")) == []

    def test_excludes_structural_channels_and_unauthorized_streams(self, bus: Bus) -> None:
        _project(bus)
        _project(bus, "secret")
        _grant_stream(bus, "project:team/coordination", "bob")
        bus.publish("broadcast:news", "alice", "chat", "x")
        bus.publish("dm:alice:bob", "alice", "chat", "x")
        ctx = _ctx(bus)
        streams = list_streams(ctx, Principal.user("bob"), StreamsRequest())
        assert [s.name for s in streams] == ["project:team/coordination"]

    def test_retention_is_included_when_set(self, bus: Bus) -> None:
        _project(bus)
        ctx = _ctx(bus)
        create_channel(
            ctx,
            Principal.user("alice"),
            ChannelCreateRequest(
                name="project:team/retained",
                type="log",
                retention=RetentionPolicy(max_messages=5),
            ),
        )
        streams = list_streams(
            ctx, Principal.user("alice"), StreamsRequest(namespace="project:team")
        )
        retained = next(s for s in streams if s.name == "project:team/retained")
        assert retained.to_dict()["retention"] == {
            "max_messages": 5,
            "max_bytes": None,
            "compaction": "none",
            "ttl_seconds": None,
        }


class TestUnavailableBackends:
    def test_pattern_and_registry_operations_return_unavailable(self, tmp_path) -> None:
        bus = Bus(backend=MaildirBackend(str(tmp_path / "maildir")))
        try:
            ctx = _ctx(bus)
            alice = Principal.user("alice")
            with pytest.raises(OperationError) as exc:
                create(ctx, alice, SubscriptionCreateRequest(stream="project:team/*"))
            assert exc.value.kind == "unavailable"
            with pytest.raises(OperationError) as exc:
                list_streams(ctx, alice, StreamsRequest())
            assert exc.value.kind == "unavailable"

            # A pattern row present in the fallback store still cannot poll.
            row = bus.create_or_get_subscription("alice", "", "project:team/*", "pull", None)
            with pytest.raises(OperationError) as exc:
                poll(ctx, alice, row.id, SubscriptionPollRequest())
            assert exc.value.kind == "unavailable"
            with pytest.raises(OperationError) as exc:
                unread(ctx, alice, row.id, SubscriptionUnreadRequest())
            assert exc.value.kind == "unavailable"
        finally:
            bus.close()


class TestAdminCounts:
    def test_pattern_subscription_counts_each_matched_channel_once(self, bus: Bus) -> None:
        _project(bus)
        ctx = _ctx(bus)
        alice = Principal.user("alice")
        create(ctx, alice, SubscriptionCreateRequest(stream="project:team/*"))
        create(
            ctx, alice, SubscriptionCreateRequest(stream="project:team/*", filter={"kind": "task"})
        )
        create(ctx, alice, SubscriptionCreateRequest(stream="project:team/coordination"))
        summaries = {row.name: row for row in admin.channels(ctx, Principal.admin())}
        assert "project:team/*" not in summaries
        assert summaries["project:team/coordination"].subscription_count == 3
        assert summaries["project:team/reviews"].subscription_count == 2
        assert summaries["project:team/tasks"].subscription_count == 2
        assert summaries["project:team/decisions"].subscription_count == 2


class TestHTTPRoutes:
    @pytest.fixture()
    def server(self, tmp_path):
        bus = Bus(backend=MemoryBackend())
        _project(bus)
        _grant_stream(bus, "project:team/coordination", "bob")
        store = TokenStore(str(tmp_path / "tokens.db"))
        tokens = {
            user: store.create_token(user_id=user, label=user)["token"] for user in ("alice", "bob")
        }
        adapter = HttpAdapter(host="127.0.0.1", port=0, token_store=store)
        server = MansioServer(bus)
        server.add_adapter(adapter)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        time.sleep(0.3)
        host, port = adapter.address
        yield f"http://{host}:{port}", tokens, bus
        server.shutdown()
        bus.close()

    def test_streams_route_auth_bounds_and_shape(self, server) -> None:
        url, tokens, bus = server
        bus.publish("project:team/coordination", "alice", "chat", "hi")
        host, port = urllib.parse.urlparse(url).hostname, urllib.parse.urlparse(url).port

        def call(method, path, token=None, body=None):
            conn = http.client.HTTPConnection(host, port, timeout=5)
            headers = {}
            if token:
                headers["Authorization"] = f"Bearer {token}"
            raw = None
            if body is not None:
                raw = json.dumps(body).encode()
                headers["Content-Type"] = "application/json"
            conn.request(method, path, body=raw, headers=headers)
            response = conn.getresponse()
            data = json.loads(response.read().decode() or "{}")
            conn.close()
            return response.status, data

        status, data = call("GET", "/v1/streams?namespace=project:team", tokens["alice"])
        assert status == 200
        rows = {row["name"]: row for row in data["streams"]}
        assert set(rows) == {
            "project:team/coordination",
            "project:team/tasks",
            "project:team/reviews",
            "project:team/decisions",
        }
        assert rows["project:team/tasks"]["type"] == "queue"
        assert rows["project:team/tasks"]["delivery"] == "lease"
        assert rows["project:team/tasks"]["access"] == "policy"
        assert "retention" not in rows["project:team/tasks"]

        status, data = call("GET", "/v1/streams?namespace=project:team", tokens["bob"])
        assert status == 200
        assert [row["name"] for row in data["streams"]] == ["project:team/coordination"]

        assert call("GET", "/v1/streams?namespace=bad", tokens["alice"])[0] == 400
        assert call("GET", "/v1/streams?type=bogus", tokens["alice"])[0] == 400
        status, data = call("GET", "/v1/streams?namespace=project:missing", tokens["alice"])
        assert (status, data) == (200, {"streams": []})
        # /v1/channels keeps its existing response shape.
        status, data = call("GET", "/v1/channels", tokens["alice"])
        assert status == 200
        assert isinstance(data["channels"], list)
        assert "project:team/coordination" in data["channels"]

    def test_pattern_subscription_advance_rejected_and_client_round_trip(self, server) -> None:
        url, tokens, bus = server
        host, port = urllib.parse.urlparse(url).hostname, urllib.parse.urlparse(url).port

        def call(method, path, token, body=None):
            conn = http.client.HTTPConnection(host, port, timeout=5)
            headers = {"Authorization": f"Bearer {token}"}
            raw = None
            if body is not None:
                raw = json.dumps(body).encode()
                headers["Content-Type"] = "application/json"
            conn.request(method, path, body=raw, headers=headers)
            response = conn.getresponse()
            data = json.loads(response.read().decode() or "{}")
            conn.close()
            return response.status, data

        status, data = call(
            "POST",
            "/v1/subscriptions",
            tokens["alice"],
            {"stream": "project:team/*", "mode": "pull"},
        )
        assert status == 200
        sub = data["subscription"]
        assert sub["stream"] == "project:team/*"
        assert sub["cursor"] == ""

        status, data = call(
            "POST",
            f"/v1/subscriptions/{sub['id']}/advance",
            tokens["alice"],
            {"cursor": "01a2-0001"},
        )
        assert status == 400
        assert data["error"] == "Bad Request"

        from mansio_client import MansioClient

        bus.publish("project:team/coordination", "bob", "chat", "hello")
        with MansioClient(url, "alice", token=tokens["alice"]) as client:
            first = client.channel_poll("project:team/*")
            assert [(m.channel, m.payload) for m in first] == [
                ("project:team/coordination", "hello")
            ]
            assert client.channel_poll("project:team/*") == []
            assert client.check_unread() == {}
            assert "project:team/coordination" in {
                row["name"] for row in client.stream_list(namespace="project:team")
            }

    def test_maildir_http_returns_503(self, tmp_path) -> None:
        bus = Bus(backend=MaildirBackend(str(tmp_path / "maildir")))
        store = TokenStore(str(tmp_path / "tokens.db"))
        token = store.create_token(user_id="alice", label="alice")["token"]
        adapter = HttpAdapter(host="127.0.0.1", port=0, token_store=store)
        server = MansioServer(bus)
        server.add_adapter(adapter)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        time.sleep(0.3)
        host, port = adapter.address
        try:
            conn = http.client.HTTPConnection(host, port, timeout=5)
            conn.request(
                "GET",
                "/v1/streams",
                headers={"Authorization": f"Bearer {token}"},
            )
            response = conn.getresponse()
            response.read()
            conn.close()
            assert response.status == 503

            conn = http.client.HTTPConnection(host, port, timeout=5)
            conn.request(
                "POST",
                "/v1/subscriptions",
                body=json.dumps({"stream": "project:team/*", "mode": "pull"}).encode(),
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                },
            )
            response = conn.getresponse()
            response.read()
            conn.close()
            assert response.status == 503
        finally:
            server.shutdown()
            bus.close()


def test_sqlite_v8_to_v9_migration_adds_subscription_cursors(tmp_path) -> None:
    path = tmp_path / "v8.db"
    backend = SQLiteBackend(str(path))
    backend.create_or_get_subscription("alice", "", "project:team/*", "pull", None)
    backend.close()

    with sqlite3.connect(path) as raw:
        raw.execute("DROP TABLE subscription_cursors")
        raw.execute("UPDATE _meta SET value = '8' WHERE key = 'schema_version'")
        raw.commit()

    reopened = SQLiteBackend(str(path))
    try:
        tables = {
            row[0]
            for row in reopened._conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert "subscription_cursors" in tables
        row = reopened._conn.execute(
            "SELECT value FROM _meta WHERE key = 'schema_version'"
        ).fetchone()
        assert row[0] == "9"
    finally:
        reopened.close()
