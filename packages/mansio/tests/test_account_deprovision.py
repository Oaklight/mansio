"""Phase 2 account deprovision: cleanup, dry-run, ownership and roster tests."""

from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace

import pytest
from mansio._vendor.httpclient import Client as HttpClient
from mansio.admin.server import AdminServer
from mansio.authz import ARCHIVE_OWNER, ChannelAuthorizer, broadcast_write_allowed
from mansio.backends import MaildirBackend, MemoryBackend, SQLiteBackend
from mansio.bus import Bus
from mansio.operations import OperationContext, OperationError
from mansio.operations import admin as admin_ops
from mansio.principal import Principal
from mansio.token_store import TokenStore
from mansio_core.contracts.admin import DeprovisionRequest
from mansio_core.contracts.base import message_to_dict
from mansio_core.types import ACLEntry

SHARED_CHANNELS = (
    "broadcast:ops",
    "review:verdicts",
    "decisions:log",
    "dm:agent-alice:agent-bob",
    "project:alpha",
)
OWNED_CHANNELS = {"broadcast:ops", "project:alpha"}
DM_CHANNEL = "dm:agent-alice:agent-bob"
SELF_DM_CHANNEL = "dm:agent-alice:agent-alice"


def _seed(bus: Bus, store: TokenStore) -> None:
    """Create one user to deprovision and one successor in the same account."""
    store.create_token("agent-alice", "alice", account_id="account-a")
    store.create_token("agent-bob", "bob", account_id="account-a")

    message_id = bus.publish("broadcast:ops", "agent-alice", "notice", "shared notice")
    bus.publish(
        "review:verdicts", "agent-alice", "verdict", "approve", metadata={"kind": "verdict"}
    )
    bus.publish("decisions:log", "agent-alice", "decision", "ship", metadata={"kind": "decision"})
    bus.publish("dm:agent-alice:agent-bob", "agent-alice", "chat", "hello")
    bus.ensure_channel(
        "project:alpha",
        "agent-alice",
        visibility="private",
        acl=[
            ACLEntry("project:alpha", "agent-alice", "owner"),
            ACLEntry("project:alpha", "agent-bob", "member", granted_by="agent-alice"),
        ],
    )

    bus.heartbeat("agent-alice")
    bus.heartbeat("agent-alice", session_id="sess-1")
    bus.heartbeat("agent-bob")
    bus.put_cursors("agent-alice", "", {"broadcast:ops": message_id})
    bus.put_cursors("agent-alice", "sess-1", {"broadcast:ops": message_id})
    bus.publish(
        "_system:cursors:agent-alice",
        "agent-alice",
        "cursor_snapshot",
        json.dumps({"broadcast:ops": message_id}),
    )

    for index in range(2):
        bus.publish("queue:tasks", "agent-alice", "task", f"task-{index}", queue=True)
    bus.queue_claim("queue:tasks", "agent-alice")
    bus.queue_claim("queue:tasks", "agent-bob")


def _dump(bus: Bus) -> dict[str, list[dict]]:
    """Return every stored column of the shared records."""
    return {
        name: [message_to_dict(message) for message in bus.query(name, limit=1000)]
        for name in SHARED_CHANNELS
    }


def _audit_events(bus: Bus) -> list:
    """Return deprovision audit records from the system channel."""
    return [
        message
        for message in bus.query("_system:audit", msg_type="account_deprovision", limit=1000)
    ]


@pytest.fixture()
def world(tmp_path):
    bus = Bus(backend=MemoryBackend())
    store = TokenStore(str(tmp_path / "tokens.db"))
    ctx = OperationContext(
        bus=bus,
        authz=ChannelAuthorizer(bus),
        token_store=store,
        allow_unauthenticated=False,
    )
    _seed(bus, store)
    yield SimpleNamespace(bus=bus, store=store, ctx=ctx)
    bus.close()


class TestDeprovisionPlan:
    def test_requires_admin(self, world) -> None:
        with pytest.raises(OperationError, match="Admin endpoints") as failure:
            admin_ops.deprovision(
                world.ctx, Principal.user("agent-alice"), DeprovisionRequest("agent-alice")
            )
        assert failure.value.kind == "forbidden"

    def test_invalid_user_id_is_bad_request(self, world) -> None:
        with pytest.raises(OperationError, match="user_id") as failure:
            admin_ops.deprovision(world.ctx, Principal.admin(), DeprovisionRequest("Bad ID"))
        assert failure.value.kind == "bad_request"

    def test_never_existing_user_is_not_found(self, world) -> None:
        for dry_run in (False, True):
            with pytest.raises(OperationError, match="ghost-agent") as failure:
                admin_ops.deprovision(
                    world.ctx,
                    Principal.admin(),
                    DeprovisionRequest("ghost-agent", dry_run=dry_run),
                )
            assert failure.value.kind == "not_found"

    def test_dry_run_reports_the_full_plan_without_mutating(self, world) -> None:
        before = _dump(world.bus)
        report = admin_ops.deprovision(
            world.ctx, Principal.admin(), DeprovisionRequest("agent-alice", dry_run=True)
        )
        assert report.dry_run is True
        assert report.tokens_revoked == 1
        assert report.acl_entries_removed == 2
        assert report.presence_rows_removed == 2
        assert report.cursor_rows_removed == 3
        assert report.claims_released == 1
        assert set(report.channels_transferred) == OWNED_CHANNELS
        assert report.channels_archived == []
        assert report.audit_event_id is None
        assert report.already_deprovisioned is False
        assert _dump(world.bus) == before
        assert len(world.store.list_user_tokens("agent-alice")) == 1
        assert _audit_events(world.bus) == []

    def test_dry_run_counts_cursor_only_sessions(self, world) -> None:
        message_id = world.bus.query("broadcast:ops", limit=1)[0].id
        world.bus.put_cursors("agent-alice", "cursor-only", {"broadcast:ops": message_id})
        before = world.bus.get_cursors("agent-alice", "cursor-only")

        report = admin_ops.deprovision(
            world.ctx, Principal.admin(), DeprovisionRequest("agent-alice", dry_run=True)
        )
        assert report.cursor_rows_removed == 4
        assert world.bus.get_cursors("agent-alice", "cursor-only") == before

    def test_cursor_session_enumeration_failure_is_tolerated(self, world, monkeypatch) -> None:
        def fail(_self, _user_id):
            raise NotImplementedError

        monkeypatch.setattr(Bus, "cursor_sessions", fail)
        report = admin_ops.deprovision(
            world.ctx, Principal.admin(), DeprovisionRequest("agent-alice", dry_run=True)
        )
        assert report.cursor_rows_removed == 3

    def test_legacy_cursor_count_parity_without_channel_deletion(self, world, monkeypatch) -> None:
        monkeypatch.setattr(Bus, "channel_deletion_supported", property(lambda _self: False))
        plan = admin_ops.deprovision(
            world.ctx, Principal.admin(), DeprovisionRequest("agent-alice", dry_run=True)
        )
        applied = admin_ops.deprovision(
            world.ctx, Principal.admin(), DeprovisionRequest("agent-alice")
        )
        assert plan.cursor_rows_removed == applied.cursor_rows_removed == 2
        assert "_system:cursors:agent-alice" in world.bus.channels()
        repeat = admin_ops.deprovision(
            world.ctx, Principal.admin(), DeprovisionRequest("agent-alice")
        )
        assert repeat.already_deprovisioned is True

    def test_missing_token_store_is_unavailable(self, tmp_path) -> None:
        bus = Bus(backend=MemoryBackend())
        ctx = OperationContext(
            bus=bus,
            authz=ChannelAuthorizer(bus),
            token_store=None,
            allow_unauthenticated=False,
        )
        with pytest.raises(OperationError) as failure:
            admin_ops.deprovision(ctx, Principal.admin(), DeprovisionRequest("agent-alice"))
        assert failure.value.kind == "unavailable"
        bus.close()

    def test_dry_run_and_apply_report_the_same_counts(self, world) -> None:
        plan = admin_ops.deprovision(
            world.ctx, Principal.admin(), DeprovisionRequest("agent-alice", dry_run=True)
        )
        applied = admin_ops.deprovision(
            world.ctx, Principal.admin(), DeprovisionRequest("agent-alice")
        )
        assert plan.tokens_revoked == applied.tokens_revoked
        assert plan.acl_entries_removed == applied.acl_entries_removed
        assert plan.presence_rows_removed == applied.presence_rows_removed
        assert plan.cursor_rows_removed == applied.cursor_rows_removed
        assert plan.claims_released == applied.claims_released
        assert set(plan.channels_transferred) == set(applied.channels_transferred)


class TestDeprovisionApply:
    def test_cleans_owned_records_and_preserves_shared_messages(self, world) -> None:
        before = _dump(world.bus)
        claims = {
            message.id: world.bus.queue_status(message.id)
            for message in world.bus.query("queue:tasks", limit=100)
        }
        alice_claim = next(
            message_id
            for message_id, state in claims.items()
            if state and state["claimed_by"] == "agent-alice"
        )
        bob_claim = next(
            message_id
            for message_id, state in claims.items()
            if state and state["claimed_by"] == "agent-bob"
        )
        report = admin_ops.deprovision(
            world.ctx, Principal.admin(), DeprovisionRequest("agent-alice")
        )

        assert report.tokens_revoked == 1
        assert report.acl_entries_removed == 2
        assert report.presence_rows_removed == 2
        assert report.cursor_rows_removed == 3
        assert report.claims_released == 1
        assert report.audit_event_id is not None
        assert world.store.list_user_tokens("agent-alice") == []

        for name in world.bus.channels():
            assert all(entry.user_id != "agent-alice" for entry in world.bus.get_acl(name))
        bob_grant = next(
            entry for entry in world.bus.get_acl("project:alpha") if entry.user_id == "agent-bob"
        )
        assert bob_grant.granted_by == "agent-alice"
        assert all(row.user_id != "agent-alice" for row in world.bus.users(timeout_seconds=10**9))
        assert world.bus.get_cursors("agent-alice", "") == {}
        assert world.bus.get_cursors("agent-alice", "sess-1") == {}
        assert "_system:cursors:agent-alice" not in world.bus.channels()

        assert world.bus.queue_status(alice_claim)["status"] == "unclaimed"
        assert world.bus.queue_status(alice_claim)["claimed_by"] is None
        assert world.bus.queue_status(bob_claim)["status"] == "claimed"
        assert world.bus.queue_status(bob_claim)["claimed_by"] == "agent-bob"

        assert _dump(world.bus) == before
        for name in SHARED_CHANNELS:
            assert [message_to_dict(m) for m in world.bus.query(name)] == before[name]
        for name in OWNED_CHANNELS:
            assert world.bus.get_channel_meta(name) is not None
        assert world.bus.get_channel_meta("broadcast:ops").owner == "agent-bob"
        assert broadcast_write_allowed(world.bus, "broadcast:ops", "agent-alice") is False
        assert broadcast_write_allowed(world.bus, "broadcast:ops", "agent-bob") is True

        events = _audit_events(world.bus)
        assert len(events) == 1
        assert events[0].id == report.audit_event_id
        assert json.loads(events[0].payload)["user_id"] == "agent-alice"

    def test_dm_channel_is_never_transferred(self, world) -> None:
        report = admin_ops.deprovision(
            world.ctx, Principal.admin(), DeprovisionRequest("agent-alice")
        )
        assert DM_CHANNEL not in report.channels_transferred
        assert DM_CHANNEL not in report.channels_archived
        assert world.bus.get_channel_meta(DM_CHANNEL).owner == "agent-alice"

    def test_archived_dm_is_repaired_to_surviving_participant(self, world) -> None:
        world.bus.update_channel(DM_CHANNEL, owner=ARCHIVE_OWNER)

        plan = admin_ops.deprovision(
            world.ctx, Principal.admin(), DeprovisionRequest("agent-alice", dry_run=True)
        )
        assert plan.channels_repaired == [DM_CHANNEL]
        assert world.bus.get_channel_meta(DM_CHANNEL).owner == ARCHIVE_OWNER

        repeated_plan = admin_ops.deprovision(
            world.ctx, Principal.admin(), DeprovisionRequest("agent-alice", dry_run=True)
        )
        assert repeated_plan.channels_repaired == [DM_CHANNEL]
        assert world.bus.get_channel_meta(DM_CHANNEL).owner == ARCHIVE_OWNER

        applied = admin_ops.deprovision(
            world.ctx, Principal.admin(), DeprovisionRequest("agent-alice")
        )
        assert applied.channels_repaired == [DM_CHANNEL]
        assert world.bus.get_channel_meta(DM_CHANNEL).owner == "agent-bob"
        assert json.loads(_audit_events(world.bus)[0].payload)["channels_repaired"] == [DM_CHANNEL]

        repeat = admin_ops.deprovision(
            world.ctx, Principal.admin(), DeprovisionRequest("agent-alice")
        )
        assert repeat.already_deprovisioned is True
        assert repeat.channels_repaired == []
        assert world.bus.get_channel_meta(DM_CHANNEL).owner == "agent-bob"
        assert len(_audit_events(world.bus)) == 1

    def test_archived_self_dm_is_left_archived(self, world) -> None:
        world.bus.ensure_channel(SELF_DM_CHANNEL, ARCHIVE_OWNER)

        plan = admin_ops.deprovision(
            world.ctx, Principal.admin(), DeprovisionRequest("agent-alice", dry_run=True)
        )
        assert plan.channels_repaired == []

        applied = admin_ops.deprovision(
            world.ctx, Principal.admin(), DeprovisionRequest("agent-alice")
        )
        assert applied.channels_repaired == []
        assert world.bus.get_channel_meta(SELF_DM_CHANNEL).owner == ARCHIVE_OWNER
        assert json.loads(_audit_events(world.bus)[0].payload)["channels_repaired"] == []

    def test_failed_channel_update_is_not_reported(self, world, monkeypatch) -> None:
        world.bus.update_channel(DM_CHANNEL, owner=ARCHIVE_OWNER)
        monkeypatch.setattr(Bus, "update_channel", lambda _self, _name, **_kwargs: False)

        report = admin_ops.deprovision(
            world.ctx, Principal.admin(), DeprovisionRequest("agent-alice")
        )
        assert report.channels_transferred == []
        assert report.channels_archived == []
        assert report.channels_repaired == []

    def test_archived_dm_without_survivor_is_left_archived(self, tmp_path) -> None:
        bus = Bus(backend=MemoryBackend())
        store = TokenStore(str(tmp_path / "archived-dm.db"))
        ctx = OperationContext(
            bus=bus,
            authz=ChannelAuthorizer(bus),
            token_store=store,
            allow_unauthenticated=False,
        )
        store.create_token("agent-alice", "alice", account_id="account-a")
        bus.ensure_channel(DM_CHANNEL, ARCHIVE_OWNER)

        report = admin_ops.deprovision(ctx, Principal.admin(), DeprovisionRequest("agent-alice"))
        assert report.channels_repaired == []
        assert bus.get_channel_meta(DM_CHANNEL).owner == ARCHIVE_OWNER
        bus.close()

    def test_repeat_is_a_noop(self, world) -> None:
        admin_ops.deprovision(world.ctx, Principal.admin(), DeprovisionRequest("agent-alice"))
        repeat = admin_ops.deprovision(
            world.ctx, Principal.admin(), DeprovisionRequest("agent-alice")
        )
        assert repeat.already_deprovisioned is True
        assert repeat.tokens_revoked == 0
        assert repeat.audit_event_id is None
        assert len(_audit_events(world.bus)) == 1

    def test_owned_channel_is_archived_when_no_successor_exists(self, tmp_path) -> None:
        bus = Bus(backend=MemoryBackend())
        store = TokenStore(str(tmp_path / "solo.db"))
        ctx = OperationContext(
            bus=bus,
            authz=ChannelAuthorizer(bus),
            token_store=store,
            allow_unauthenticated=False,
        )
        store.create_token("agent-alice", "alice", account_id="account-a")
        bus.publish("broadcast:solo", "agent-alice", "notice", "keep this")
        before = bus.query("broadcast:solo")

        report = admin_ops.deprovision(ctx, Principal.admin(), DeprovisionRequest("agent-alice"))
        assert report.channels_archived == ["broadcast:solo"]
        assert report.channels_transferred == []
        assert bus.get_channel_meta("broadcast:solo").owner == "_system:archive"
        assert bus.query("broadcast:solo") == before
        assert broadcast_write_allowed(bus, "broadcast:solo", "agent-alice") is False
        assert broadcast_write_allowed(bus, "broadcast:solo", "agent-bob") is False
        bus.close()

    def test_archived_public_channel_is_read_only(self, tmp_path) -> None:
        bus = Bus(backend=MemoryBackend())
        store = TokenStore(str(tmp_path / "solo-plain.db"))
        ctx = OperationContext(
            bus=bus,
            authz=ChannelAuthorizer(bus),
            token_store=store,
            allow_unauthenticated=False,
        )
        store.create_token("agent-alice", "alice", account_id="account-a")
        bus.ensure_channel("project:plain", "agent-alice", visibility="public")
        bus.publish("project:plain", "agent-alice", "chat", "keep this")

        report = admin_ops.deprovision(ctx, Principal.admin(), DeprovisionRequest("agent-alice"))
        assert report.channels_archived == ["project:plain"]
        assert bus.get_channel_meta("project:plain").owner == "_system:archive"
        assert ChannelAuthorizer(bus).publish_denial("agent-bob", "project:plain") is not None
        assert [message.payload for message in bus.query("project:plain")] == ["keep this"]
        bus.close()

    def test_sqlite_shared_message_columns_are_unchanged(self, tmp_path) -> None:
        db_path = tmp_path / "state-raw.db"
        bus = Bus(backend=SQLiteBackend(str(db_path)))
        store = TokenStore(str(tmp_path / "tokens-raw.db"))
        ctx = OperationContext(
            bus=bus,
            authz=ChannelAuthorizer(bus),
            token_store=store,
            allow_unauthenticated=False,
        )
        _seed(bus, store)
        query = "SELECT * FROM messages WHERE channel IN (?, ?, ?, ?, ?) ORDER BY id"

        with sqlite3.connect(db_path) as conn:
            before = conn.execute(query, SHARED_CHANNELS).fetchall()
        assert before

        admin_ops.deprovision(ctx, Principal.admin(), DeprovisionRequest("agent-alice"))
        with sqlite3.connect(db_path) as conn:
            after = conn.execute(query, SHARED_CHANNELS).fetchall()
        assert after == before
        bus.close()

    def test_sqlite_backend_cleans_presence_cursors_and_claims(self, tmp_path) -> None:
        bus = Bus(backend=SQLiteBackend(str(tmp_path / "state.db")))
        store = TokenStore(str(tmp_path / "tokens.db"))
        ctx = OperationContext(
            bus=bus,
            authz=ChannelAuthorizer(bus),
            token_store=store,
            allow_unauthenticated=False,
        )
        store.create_token("agent-alice", "alice", account_id="account-a")
        message_id = bus.publish("broadcast:solo", "agent-alice", "notice", "keep")
        bus.heartbeat("agent-alice")
        bus.heartbeat("agent-alice", session_id="s1")
        bus.put_cursors("agent-alice", "", {"broadcast:solo": message_id})
        bus.publish("queue:tasks", "agent-alice", "task", "work", queue=True)
        claim = bus.queue_claim("queue:tasks", "agent-alice")
        assert claim is not None

        report = admin_ops.deprovision(ctx, Principal.admin(), DeprovisionRequest("agent-alice"))
        assert report.presence_rows_removed == 2
        assert report.cursor_rows_removed == 1
        assert report.claims_released == 1
        released = bus.queue_status(claim.message.id)
        assert released is not None
        assert released["status"] == "unclaimed"
        assert bus.get_cursors("agent-alice", "") == {}
        assert bus.get_channel_meta("broadcast:solo").owner == "_system:archive"
        assert bus.query("broadcast:solo")
        bus.close()

    def test_maildir_backend_cleans_presence_legacy_cursors_and_claims(self, tmp_path) -> None:
        bus = Bus(backend=MaildirBackend(tmp_path / "deprovision-maildir"))
        store = TokenStore(str(tmp_path / "tokens-maildir.db"))
        ctx = OperationContext(
            bus=bus,
            authz=ChannelAuthorizer(bus),
            token_store=store,
            allow_unauthenticated=False,
        )
        store.create_token("agent-alice", "alice", account_id="account-a")
        bus.heartbeat("agent-alice")
        bus.heartbeat("agent-alice", session_id="s1")
        bus.publish("_system:cursors:agent-alice", "agent-alice", "cursor_snapshot", "{}")
        bus.publish("queue:tasks", "agent-alice", "task", "work", queue=True)
        claim = bus.queue_claim("queue:tasks", "agent-alice")
        assert claim is not None

        report = admin_ops.deprovision(ctx, Principal.admin(), DeprovisionRequest("agent-alice"))
        assert report.tokens_revoked == 1
        assert report.presence_rows_removed == 2
        assert isinstance(report.presence_rows_removed, int)
        assert report.cursor_rows_removed == 1
        assert report.claims_released == 1
        assert all(row.user_id != "agent-alice" for row in bus.users(timeout_seconds=10**9))
        assert "_system:cursors:agent-alice" not in bus.channels()
        released = bus.queue_status(claim.message.id)
        assert released is not None
        assert released["status"] == "unclaimed"
        assert released["claimed_by"] is None
        reclaimed = bus.queue_claim("queue:tasks", "agent-bob")
        assert reclaimed is not None
        assert reclaimed.message.id == claim.message.id
        bus.close()

    def test_supertoken_and_other_account_members_survive(self, world) -> None:
        world.store.create_token(None, "ops")
        admin_ops.deprovision(world.ctx, Principal.admin(), DeprovisionRequest("agent-alice"))
        remaining = world.store.list_tokens()
        assert len(remaining) == 2
        assert {entry["account_id"] for entry in remaining} == {None, "account-a"}


@pytest.fixture()
def admin_api(tmp_path):
    bus = Bus(backend=MemoryBackend())
    store = TokenStore(str(tmp_path / "admin-deprovision.db"))
    _seed(bus, store)
    server = AdminServer(bus, port=0, auth_password="secret123", token_store=store)
    info = server.start()
    http = HttpClient()
    try:
        login = http.post(f"{info.url}/api/login", json={"password": "secret123"})
        assert login.status_code == 200
        yield info.url, store, bus, http
    finally:
        http.close()
        server.stop()
        bus.close()


class TestDeprovisionRoute:
    def test_session_and_action_header_gate(self, admin_api) -> None:
        url, store, _bus, http = admin_api
        path = f"{url}/api/users/agent-alice/deprovision"
        assert http.post(path, json={}).status_code == 403
        assert (
            http.post(path, json={}, headers={"X-Mansio-Admin-Action": "deprovision"}).status_code
            == 200
        )

    def test_cross_origin_is_rejected(self, admin_api) -> None:
        url, _store, _bus, http = admin_api
        response = http.post(
            f"{url}/api/users/agent-alice/deprovision",
            json={"dry_run": True},
            headers={"X-Mansio-Admin-Action": "deprovision", "Origin": "http://evil.example"},
        )
        assert response.status_code == 403
        assert "Cross-origin" in response.json()["message"]

    def test_dry_run_apply_and_repeat(self, admin_api) -> None:
        url, store, _bus, http = admin_api
        path = f"{url}/api/users/agent-alice/deprovision"
        headers = {"X-Mansio-Admin-Action": "deprovision"}

        response = http.post(path, json={"dry_run": True}, headers=headers)
        assert response.status_code == 200
        body = response.json()
        assert body["dry_run"] is True
        assert body["tokens_revoked"] == 1
        assert "audit_event_id" not in body
        assert len(store.list_user_tokens("agent-alice")) == 1

        response = http.post(path, json={}, headers=headers)
        assert response.status_code == 200
        assert response.json()["audit_event_id"]
        assert store.list_user_tokens("agent-alice") == []

        response = http.post(path, json={}, headers=headers)
        assert response.json()["already_deprovisioned"] is True

    def test_unknown_user_is_not_found(self, admin_api) -> None:
        url, _store, _bus, http = admin_api
        path = f"{url}/api/users/ghost-agent/deprovision"
        headers = {"X-Mansio-Admin-Action": "deprovision"}
        for payload in ({}, {"dry_run": True}):
            response = http.post(path, json=payload, headers=headers)
            assert response.status_code == 404
            assert "ghost-agent" in response.json()["message"]

    def test_deprovision_without_token_store_is_503(self, tmp_path) -> None:
        bus = Bus(backend=MemoryBackend())
        server = AdminServer(bus, port=0, auth_password="secret123", token_store=None)
        info = server.start()
        http = HttpClient()
        try:
            assert (
                http.post(f"{info.url}/api/login", json={"password": "secret123"}).status_code
                == 200
            )
            response = http.post(
                f"{info.url}/api/users/ghost-agent/deprovision",
                json={},
                headers={"X-Mansio-Admin-Action": "deprovision"},
            )
            assert response.status_code == 503
        finally:
            http.close()
            server.stop()
            bus.close()

    def test_invalid_payload_is_bad_request(self, admin_api) -> None:
        url, _store, _bus, http = admin_api
        response = http.post(
            f"{url}/api/users/agent-alice/deprovision",
            json={"dry_run": "yes"},
            headers={"X-Mansio-Admin-Action": "deprovision"},
        )
        assert response.status_code == 400
        assert "boolean" in response.json()["message"]


class TestAccountAwareListings:
    def test_roster_groups_by_account_and_default_is_unchanged(self, admin_api) -> None:
        url, _store, bus, http = admin_api
        bus.heartbeat("agent-alice", {"runtime": "claude"})
        default = http.get(f"{url}/api/users").json()
        assert "groups" not in default
        assert {user["user_id"] for user in default["users"]} == {"agent-alice", "agent-bob"}
        assert all("account_id" not in user for user in default["users"])

        grouped = http.get(f"{url}/api/users?group=account").json()
        assert [group["account_id"] for group in grouped["groups"]] == ["account-a"]
        by_user = {user["user_id"]: user for user in grouped["groups"][0]["users"]}
        assert by_user["agent-alice"]["presence_metadata"] == {"runtime": "claude"}
        assert by_user["agent-bob"]["presence_metadata"] is None
        assert {user["user_id"] for user in grouped["groups"][0]["users"]} == {
            "agent-alice",
            "agent-bob",
        }

    def test_token_list_can_filter_by_account(self, admin_api) -> None:
        url, store, _bus, http = admin_api
        store.create_token(None, "ops")
        all_tokens = http.get(f"{url}/api/tokens").json()["tokens"]
        scoped = http.get(f"{url}/api/tokens?account_id=account-a").json()["tokens"]
        assert len(all_tokens) == 3
        assert {entry["account_id"] for entry in scoped} == {"account-a"}
        assert len(scoped) == 2
        assert http.get(f"{url}/api/tokens?account_id=Bad%20ID").status_code == 400
