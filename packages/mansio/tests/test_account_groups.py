"""Account phase 3 slice 2a: ACL groups, ``group:<id>`` grantees, expansion."""

from __future__ import annotations

import inspect
import sqlite3

import pytest
from mansio.authz import ChannelAuthorizer, access_allowed, broadcast_write_allowed
from mansio.backends import MemoryBackend, SQLiteBackend
from mansio.backends.sqlite import SCHEMA_VERSION, check_schema
from mansio.bus import Bus
from mansio.operations import OperationContext, OperationError
from mansio.operations import acl as acl_ops
from mansio.operations import admin as admin_ops
from mansio.principal import Principal
from mansio.token_store import TokenStore
from mansio_core.contracts import ACLAddRequest, ACLEntrySpec, ACLSetRequest
from mansio_core.contracts.admin import DeprovisionRequest
from mansio_core.types import (
    ALLOWED_PERMISSIONS,
    VERBS,
    ACLEntry,
    ACLGroup,
    grantee_group_id,
    group_grantee,
    is_valid_user_id,
    permission_allows,
)


@pytest.fixture(params=["memory", "sqlite"])
def bus(request, tmp_path):
    backend = (
        MemoryBackend() if request.param == "memory" else SQLiteBackend(str(tmp_path / "b.db"))
    )
    bus = Bus(backend=backend)
    yield bus
    bus.close()


def _group(bus: Bus, group_id: str, *members: str, account: str = "acme") -> None:
    bus.create_group(ACLGroup(group_id, account, created_at="2026-01-01T00:00:00+00:00"))
    for member in members:
        bus.add_group_member(group_id, member)


def _grant(bus: Bus, channel: str, grantee: str, permission: str) -> None:
    bus.add_acl_entry(ACLEntry(channel, grantee, permission))


@pytest.fixture()
def private(bus):
    """A private channel owned by ``owner-user`` that nobody else can touch."""
    bus.create_channel("project-x", "owner-user", visibility="private")
    return "project-x"


class TestGroupCrud:
    def test_create_get_list_delete(self, bus):
        _group(bus, "team-a", "alice-user")
        _group(bus, "team-b", account="beta")
        assert bus.get_group("team-a").account_id == "acme"
        assert [g.group_id for g in bus.list_groups()] == ["team-a", "team-b"]
        assert [g.group_id for g in bus.list_groups("beta")] == ["team-b"]
        assert bus.list_group_members("team-a") == ["alice-user"]
        assert bus.list_user_groups("alice-user") == ["team-a"]
        assert bus.delete_group("team-a") is True
        assert bus.get_group("team-a") is None
        assert bus.delete_group("team-a") is False
        assert bus.list_user_groups("alice-user") == []

    def test_duplicate_group_and_unknown_group_member(self, bus):
        _group(bus, "team-a")
        with pytest.raises(ValueError):
            _group(bus, "team-a")
        with pytest.raises(ValueError):
            bus.add_group_member("ghost-group", "alice-user")

    def test_membership_is_idempotent(self, bus):
        _group(bus, "team-a")
        assert bus.add_group_member("team-a", "alice-user") is True
        assert bus.add_group_member("team-a", "alice-user") is False
        assert bus.remove_group_member("team-a", "alice-user") is True
        assert bus.remove_group_member("team-a", "alice-user") is False

    def test_remove_user_from_all_groups(self, bus):
        _group(bus, "team-a", "alice-user", "bob-user")
        _group(bus, "team-b", "alice-user")
        assert bus.remove_user_from_groups("alice-user") == 2
        assert bus.list_group_members("team-a") == ["bob-user"]
        assert bus.remove_user_from_groups("alice-user") == 0

    def test_sqlite_groups_persist_across_reopen(self, tmp_path):
        path = str(tmp_path / "persist.db")
        first = Bus(backend=SQLiteBackend(path))
        first.create_channel("project-x", "owner-user", visibility="private")
        _group(first, "team-a", "alice-user")
        _grant(first, "project-x", group_grantee("team-a"), "member")
        first.close()
        second = Bus(backend=SQLiteBackend(path))
        try:
            assert second.check_access("project-x", "alice-user", "publish")
            assert not second.check_access("project-x", "bob-user", "publish")
        finally:
            second.close()


class TestExpansionEquivalence:
    """Test 11: a group grant answers like the equivalent per-user entries."""

    @pytest.mark.parametrize("permission", sorted(ALLOWED_PERMISSIONS))
    @pytest.mark.parametrize("required", [*sorted(VERBS), "write", "admin"])
    def test_group_grant_matches_user_grant(self, bus, private, permission, required):
        _group(bus, "team-a", "carol-user")
        _grant(bus, private, "bob-user", permission)
        _grant(bus, private, group_grantee("team-a"), permission)
        direct = bus.check_access(private, "bob-user", required)
        via_group = bus.check_access(private, "carol-user", required)
        assert direct == via_group == permission_allows(permission, required)
        many = bus.check_access_many([private], "carol-user", required)
        assert many == {private: via_group}

    def test_non_member_gets_nothing(self, bus, private):
        _group(bus, "team-a", "carol-user")
        _grant(bus, private, group_grantee("team-a"), "owner")
        for verb in sorted(VERBS):
            assert not bus.check_access(private, "dave-user", verb)

    def test_removed_member_loses_access_on_next_check(self, bus, private):
        _group(bus, "team-a", "carol-user")
        _grant(bus, private, group_grantee("team-a"), "member")
        assert bus.check_access(private, "carol-user", "publish")
        bus.remove_group_member("team-a", "carol-user")
        assert not bus.check_access(private, "carol-user", "publish")


class TestUnion:
    """Test 12: own entry plus group entries combine; two groups combine."""

    def test_own_read_plus_group_publish(self, bus, private):
        _group(bus, "team-a", "carol-user")
        _grant(bus, private, "carol-user", "read")
        _grant(bus, private, group_grantee("team-a"), "publish")
        assert bus.check_access(private, "carol-user", "read")
        assert bus.check_access(private, "carol-user", "publish")
        assert not bus.check_access(private, "carol-user", "manage")
        assert sorted(bus.get_effective_permissions(private, "carol-user")) == ["publish", "read"]

    def test_two_groups_combine(self, bus, private):
        _group(bus, "team-a", "carol-user")
        _group(bus, "team-b", "carol-user")
        _grant(bus, private, group_grantee("team-a"), "read")
        _grant(bus, private, group_grantee("team-b"), "manage")
        assert bus.check_access(private, "carol-user", "read")
        assert bus.check_access(private, "carol-user", "manage")
        assert not bus.check_access(private, "carol-user", "delete")

    def test_many_channels_in_one_call(self, bus):
        bus.create_channel("room-1", "owner-user", visibility="private")
        bus.create_channel("room-2", "owner-user", visibility="private")
        _group(bus, "team-a", "carol-user")
        _grant(bus, "room-1", group_grantee("team-a"), "member")
        assert bus.check_access_many(["room-1", "room-2", "room-1"], "carol-user", "publish") == {
            "room-1": True,
            "room-2": False,
        }


class TestBroadcast:
    """Test 13: group-granted broadcast publish, never the public shortcut."""

    CH = "broadcast:news"

    def _setup(self, bus):
        assert broadcast_write_allowed(bus, self.CH, "owner-user")  # owner created it
        _group(bus, "team-a", "carol-user")
        _grant(bus, self.CH, group_grantee("team-a"), "member")

    def test_group_member_may_publish_and_non_member_may_not(self, bus):
        self._setup(bus)
        assert broadcast_write_allowed(bus, self.CH, "owner-user")
        assert broadcast_write_allowed(bus, self.CH, "carol-user")
        assert not broadcast_write_allowed(bus, self.CH, "dave-user")

    def test_public_publish_does_not_leak_into_the_broadcast_rule(self, bus):
        """The channel is public, so ``check_access`` would allow everyone."""
        self._setup(bus)
        assert bus.check_access(self.CH, "dave-user", "publish") is True
        assert broadcast_write_allowed(bus, self.CH, "dave-user") is False

    def test_viewer_group_cannot_publish(self, bus):
        assert broadcast_write_allowed(bus, self.CH, "owner-user")
        _group(bus, "readers", "carol-user")
        _grant(bus, self.CH, group_grantee("readers"), "viewer")
        assert not broadcast_write_allowed(bus, self.CH, "carol-user")

    def test_removing_the_member_revokes(self, bus):
        self._setup(bus)
        bus.remove_group_member("team-a", "carol-user")
        assert not broadcast_write_allowed(bus, self.CH, "carol-user")

    def test_direct_entry_still_works(self, bus):
        assert broadcast_write_allowed(bus, self.CH, "owner-user")
        _grant(bus, self.CH, "erin-user", "publish")
        assert broadcast_write_allowed(bus, self.CH, "erin-user")


class TestAgreement:
    """Test 14: every read path agrees on one fixture of user and group entries."""

    def test_paths_agree(self, bus, private):
        _group(bus, "team-a", "carol-user", "frank-user")
        _group(bus, "team-b", "frank-user")
        _grant(bus, private, "bob-user", "member")
        _grant(bus, private, group_grantee("team-a"), "viewer")
        _grant(bus, private, group_grantee("team-b"), "publish")
        users = ["owner-user", "bob-user", "carol-user", "frank-user", "dave-user"]
        raw = {e.user_id: e.permission for e in bus.get_acl(private)}
        assert raw == {
            "bob-user": "member",
            "group:team-a": "viewer",
            "group:team-b": "publish",
        }
        for user in users:
            for verb in sorted(VERBS):
                single = bus.check_access(private, user, verb)
                many = bus.check_access_many([private], user, verb)[private]
                effective = any(
                    access_allowed("owner-user", "private", p, user, verb)
                    for p in bus.get_effective_permissions(private, user)
                ) or access_allowed("owner-user", "private", None, user, verb)
                assert single == many == effective, (user, verb)

    def test_get_acl_lists_raw_group_grantees(self, bus, private):
        _group(bus, "team-a", "carol-user")
        _grant(bus, private, group_grantee("team-a"), "member")
        assert [e.user_id for e in bus.get_acl(private)] == ["group:team-a"]


class TestSchema:
    """Test 14a: group tables without a ``SCHEMA_VERSION`` bump."""

    def _version(self, path):
        with sqlite3.connect(path) as conn:
            return conn.execute("SELECT value FROM _meta WHERE key='schema_version'").fetchone()[0]

    def test_group_tables_reach_a_database_at_the_current_version(self, tmp_path):
        path = str(tmp_path / "v.db")
        SQLiteBackend(path).close()
        with sqlite3.connect(path) as conn:
            conn.execute("DROP TABLE acl_group_members")
            conn.execute("DROP TABLE acl_groups")
        assert str(self._version(path)) == str(SCHEMA_VERSION)
        SQLiteBackend(path).close()  # an existing v-current database gets the tables
        with sqlite3.connect(path) as conn:
            names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
        assert {"acl_groups", "acl_group_members"} <= names
        assert str(self._version(path)) == str(SCHEMA_VERSION)

    def test_a_build_without_group_tables_still_opens_the_database(self, tmp_path):
        """No version bump: the schema check accepts the database as current."""
        path = str(tmp_path / "v.db")
        SQLiteBackend(path).close()
        conn = sqlite3.connect(path)
        try:
            assert check_schema(conn, path) == "current"
        finally:
            conn.close()
        assert SCHEMA_VERSION == 5  # change deliberately, with a migration, not by accident


class TestGrantee:
    """Test 15: grammar and the cross-account check in operations/acl.py."""

    def test_grantee_helpers_and_grammar(self):
        assert group_grantee("team-a") == "group:team-a"
        assert grantee_group_id("group:team-a") == "team-a"
        assert grantee_group_id("team-a") is None
        assert not is_valid_user_id("group:team-a")

    @pytest.fixture()
    def world(self, bus, tmp_path):
        store = TokenStore(str(tmp_path / "t.db"))
        store.create_token("owner-user", account_id="acme")
        store.create_token("carol-user", account_id="acme")
        store.create_token("zed-user", account_id="beta")
        bus.create_channel("project-x", "owner-user", visibility="private")
        ctx = OperationContext(
            bus=bus, authz=ChannelAuthorizer(bus), token_store=store, allow_unauthenticated=False
        )
        return ctx, store

    def test_same_account_group_grant_is_accepted(self, bus, world):
        ctx, _ = world
        _group(bus, "team-a", "carol-user", account="acme")
        entry = acl_ops.add_acl_entry(
            ctx, Principal.admin(), "project-x", ACLAddRequest("group:team-a", "member")
        )
        assert entry.user_id == "group:team-a"
        assert bus.check_access("project-x", "carol-user", "publish")

    def test_cross_account_group_is_refused_by_add_and_set(self, bus, world):
        ctx, _ = world
        _group(bus, "team-b", "zed-user", account="beta")
        with pytest.raises(OperationError) as exc:
            acl_ops.add_acl_entry(
                ctx, Principal.admin(), "project-x", ACLAddRequest("group:team-b", "member")
            )
        assert exc.value.kind == "forbidden"
        with pytest.raises(OperationError) as exc:
            acl_ops.set_acl(
                ctx,
                Principal.admin(),
                "project-x",
                ACLSetRequest([ACLEntrySpec("group:team-b", "member")]),
            )
        assert exc.value.kind == "forbidden"
        assert bus.get_acl("project-x") == []

    def test_unknown_and_malformed_group(self, bus, world):
        ctx, _ = world
        with pytest.raises(OperationError) as exc:
            acl_ops.add_acl_entry(
                ctx, Principal.admin(), "project-x", ACLAddRequest("group:ghost-group", "read")
            )
        assert exc.value.kind == "not_found"
        with pytest.raises(OperationError) as exc:
            acl_ops.add_acl_entry(
                ctx, Principal.admin(), "project-x", ACLAddRequest("group:Bad Id", "read")
            )
        assert exc.value.kind == "bad_request"

    def test_user_grantee_needs_no_group_check(self, bus, world):
        ctx, _ = world
        acl_ops.add_acl_entry(
            ctx, Principal.admin(), "project-x", ACLAddRequest("zed-user", "read")
        )
        assert [e.user_id for e in bus.get_acl("project-x")] == ["zed-user"]

    def test_group_grant_needs_a_token_store(self, bus):
        bus.create_channel("project-x", "owner-user", visibility="private")
        _group(bus, "team-a", account="acme")
        ctx = OperationContext(
            bus=bus, authz=ChannelAuthorizer(bus), token_store=None, allow_unauthenticated=False
        )
        with pytest.raises(OperationError) as exc:
            acl_ops.add_acl_entry(
                ctx, Principal.admin(), "project-x", ACLAddRequest("group:team-a", "read")
            )
        assert exc.value.kind == "bad_request"


class TestLifecycle:
    """Test 16: group deletion and deprovision."""

    def test_delete_group_removes_its_acl_entries_everywhere(self, bus):
        bus.create_channel("room-1", "owner-user", visibility="private")
        bus.create_channel("room-2", "owner-user", visibility="private")
        _group(bus, "team-a", "carol-user")
        _grant(bus, "room-1", group_grantee("team-a"), "member")
        _grant(bus, "room-2", group_grantee("team-a"), "member")
        _grant(bus, "room-2", "bob-user", "member")
        bus.delete_group("team-a")
        assert bus.get_acl("room-1") == []
        assert [e.user_id for e in bus.get_acl("room-2")] == ["bob-user"]
        assert not bus.check_access("room-1", "carol-user", "publish")

    def _deprovision_world(self, bus, tmp_path):
        store = TokenStore(str(tmp_path / "t.db"))
        store.create_token("carol-user", account_id="acme")
        store.create_token("owner-user", account_id="acme")
        bus.create_channel("project-x", "owner-user", visibility="private")
        _group(bus, "team-a", "carol-user")
        _group(bus, "team-b", "carol-user", "owner-user")
        _grant(bus, "project-x", group_grantee("team-a"), "member")
        ctx = OperationContext(
            bus=bus, authz=ChannelAuthorizer(bus), token_store=store, allow_unauthenticated=False
        )
        return ctx

    def test_deprovision_dry_run_reports_and_apply_removes_memberships(self, bus, tmp_path):
        ctx = self._deprovision_world(bus, tmp_path)
        dry = admin_ops.deprovision(
            ctx, Principal.admin(), DeprovisionRequest("carol-user", dry_run=True)
        )
        assert dry.group_memberships_removed == 2
        assert bus.list_user_groups("carol-user") == ["team-a", "team-b"]
        report = admin_ops.deprovision(ctx, Principal.admin(), DeprovisionRequest("carol-user"))
        assert report.group_memberships_removed == 2
        assert bus.list_user_groups("carol-user") == []
        assert bus.list_group_members("team-b") == ["owner-user"]
        assert not bus.check_access("project-x", "carol-user", "publish")
        # the groups and their ACL entries stay
        assert [e.user_id for e in bus.get_acl("project-x")] == ["group:team-a"]

    def test_deprovision_audit_records_the_membership_count(self, bus, tmp_path):
        import json

        ctx = self._deprovision_world(bus, tmp_path)
        report = admin_ops.deprovision(ctx, Principal.admin(), DeprovisionRequest("carol-user"))
        event = bus.query("_system:audit", limit=10)[-1]
        assert json.loads(event.payload)["group_memberships_removed"] == 2
        assert report.audit_event_id == event.id

    def test_repeat_deprovision_is_still_a_no_op(self, bus, tmp_path):
        ctx = self._deprovision_world(bus, tmp_path)
        admin_ops.deprovision(ctx, Principal.admin(), DeprovisionRequest("carol-user"))
        again = admin_ops.deprovision(ctx, Principal.admin(), DeprovisionRequest("carol-user"))
        assert again.already_deprovisioned is True


class TestSignatureGuard:
    """Test 17: the stable interface does not move."""

    def test_access_allowed_signature(self):
        assert str(inspect.signature(access_allowed)) == (
            "(owner: 'str | None', visibility: 'str | None', permission: 'str | None', "
            "user_id: 'str', required: 'str' = 'read') -> 'bool'"
        )

    def test_permission_allows_signature(self):
        assert str(inspect.signature(permission_allows)) == (
            "(permission: 'str', required: 'str') -> 'bool'"
        )
