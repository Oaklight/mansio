"""Groups admin API: operations, audit events and admin routes."""

from __future__ import annotations

import json

import pytest
from mansio._vendor.httpclient import Client as HttpClient
from mansio.admin.server import AdminServer
from mansio.authz import ChannelAuthorizer
from mansio.backends import MemoryBackend, SQLiteBackend
from mansio.bus import Bus
from mansio.operations import OperationContext, OperationError
from mansio.operations import groups as group_ops
from mansio.principal import Principal
from mansio.token_store import TokenStore
from mansio_core.contracts import ContractError
from mansio_core.contracts.admin import (
    GroupCreateRequest,
    GroupMemberRequest,
    parse_group_create,
    parse_group_member,
)
from mansio_core.types import ACLEntry


@pytest.fixture(params=["memory", "sqlite"])
def world(request, tmp_path):
    backend = (
        MemoryBackend() if request.param == "memory" else SQLiteBackend(str(tmp_path / "b.db"))
    )
    bus = Bus(backend=backend)
    store = TokenStore(str(tmp_path / "t.db"))
    store.create_token("alice-user", account_id="acme")
    store.create_token("bob-user", account_id="acme")
    store.create_token("zed-user", account_id="beta")
    ctx = OperationContext(
        bus=bus, authz=ChannelAuthorizer(bus), token_store=store, allow_unauthenticated=False
    )
    yield ctx, store, bus
    bus.close()


ADMIN = Principal.admin()


def _audit(bus):
    return bus.query("_system:audit", limit=100)


class TestParsers:
    def test_create(self):
        dto = parse_group_create({"group_id": "team-a", "account_id": "acme", "name": "Team"})
        assert dto == GroupCreateRequest("team-a", "acme", "Team")

    @pytest.mark.parametrize(
        "body",
        [
            {},
            {"group_id": "Bad Id", "account_id": "acme"},
            {"group_id": "team-a"},
            {"group_id": "team-a", "account_id": "acme", "name": 1},
            {"group_id": "team-a", "account_id": "acme", "name": "x" * 121},
            [],
        ],
    )
    def test_create_rejects(self, body):
        with pytest.raises(ContractError):
            parse_group_create(body)

    def test_member(self):
        assert parse_group_member({"user_id": "bob-user"}, "team-a") == GroupMemberRequest(
            "team-a", "bob-user"
        )
        with pytest.raises(ContractError):
            parse_group_member({"user_id": "Bad"}, "team-a")
        with pytest.raises(ContractError):
            parse_group_member({"user_id": "bob-user"}, "Bad Id")


class TestOperations:
    def test_gate_admin_only(self, world):
        ctx, _, _ = world
        calls = (
            lambda p: group_ops.group_list(ctx, p),
            lambda p: group_ops.group_get(ctx, p, "team-a"),
            lambda p: group_ops.group_create(ctx, p, GroupCreateRequest("team-a", "acme")),
            lambda p: group_ops.group_delete(ctx, p, "team-a"),
            lambda p: group_ops.group_add_member(ctx, p, GroupMemberRequest("team-a", "bob-user")),
            lambda p: group_ops.group_remove_member(ctx, p, "team-a", "bob-user"),
        )
        for call in calls:
            for principal in (Principal.user("alice-user"), Principal.supertoken()):
                with pytest.raises(OperationError) as exc:
                    call(principal)
                assert exc.value.kind == "forbidden"

    def test_create_get_list(self, world):
        ctx, _, bus = world
        report = group_ops.group_create(ctx, ADMIN, GroupCreateRequest("team-a", "acme", "Team"))
        assert report.group is not None
        assert report.group["group_id"] == "team-a" and report.group["member_count"] == 0
        group = bus.get_group("team-a")
        assert group is not None and group.name == "Team"
        group_ops.group_create(ctx, ADMIN, GroupCreateRequest("team-b", "beta"))
        assert [g["group_id"] for g in group_ops.group_list(ctx, ADMIN)] == ["team-a", "team-b"]
        assert [g["group_id"] for g in group_ops.group_list(ctx, ADMIN, "beta")] == ["team-b"]
        assert "members" not in group_ops.group_list(ctx, ADMIN)[0]
        assert group_ops.group_get(ctx, ADMIN, "team-a")["members"] == []

    def test_create_conflict_and_unknown_account(self, world):
        ctx, _, bus = world
        group_ops.group_create(ctx, ADMIN, GroupCreateRequest("team-a", "acme"))
        with pytest.raises(OperationError) as exc:
            group_ops.group_create(ctx, ADMIN, GroupCreateRequest("team-a", "acme"))
        assert exc.value.kind == "conflict"
        with pytest.raises(OperationError) as exc:
            group_ops.group_create(ctx, ADMIN, GroupCreateRequest("team-x", "ghost-acct"))
        assert exc.value.kind == "not_found"
        assert bus.get_group("team-x") is None

    def test_unknown_group_is_not_found_everywhere(self, world):
        ctx, _, _ = world
        for call in (
            lambda: group_ops.group_get(ctx, ADMIN, "ghost-group"),
            lambda: group_ops.group_delete(ctx, ADMIN, "ghost-group"),
            lambda: group_ops.group_add_member(
                ctx, ADMIN, GroupMemberRequest("ghost-group", "bob-user")
            ),
            lambda: group_ops.group_remove_member(ctx, ADMIN, "ghost-group", "bob-user"),
        ):
            with pytest.raises(OperationError) as exc:
                call()
            assert exc.value.kind == "not_found"

    def test_member_must_exist_and_share_the_account(self, world):
        ctx, _, bus = world
        group_ops.group_create(ctx, ADMIN, GroupCreateRequest("team-a", "acme"))
        with pytest.raises(OperationError) as exc:
            group_ops.group_add_member(ctx, ADMIN, GroupMemberRequest("team-a", "zed-user"))
        assert exc.value.kind == "forbidden"
        with pytest.raises(OperationError) as exc:
            group_ops.group_add_member(ctx, ADMIN, GroupMemberRequest("team-a", "ghost-user"))
        assert exc.value.kind == "not_found"
        assert bus.list_group_members("team-a") == []
        assert [e.msg_type for e in _audit(bus)] == ["account_group_created"]

    def test_add_and_remove_are_idempotent_and_audit_once(self, world):
        ctx, _, bus = world
        group_ops.group_create(ctx, ADMIN, GroupCreateRequest("team-a", "acme"))
        dto = GroupMemberRequest("team-a", "bob-user")
        assert group_ops.group_add_member(ctx, ADMIN, dto).changed is True
        again = group_ops.group_add_member(ctx, ADMIN, dto)
        assert again.changed is False and again.audit_event_id is None
        assert bus.list_group_members("team-a") == ["bob-user"]
        assert group_ops.group_remove_member(ctx, ADMIN, "team-a", "bob-user").changed is True
        gone = group_ops.group_remove_member(ctx, ADMIN, "team-a", "bob-user")
        assert gone.changed is False and gone.audit_event_id is None
        assert [e.msg_type for e in _audit(bus)] == [
            "account_group_created",
            "account_group_member_added",
            "account_group_member_removed",
        ]

    def test_delete_removes_memberships_and_acl_entries(self, world):
        ctx, _, bus = world
        group_ops.group_create(ctx, ADMIN, GroupCreateRequest("team-a", "acme"))
        group_ops.group_add_member(ctx, ADMIN, GroupMemberRequest("team-a", "bob-user"))
        bus.create_channel("room-1", "alice-user", visibility="private")
        bus.create_channel("room-2", "alice-user", visibility="private")
        bus.add_acl_entry(ACLEntry("room-1", "group:team-a", "member"))
        bus.add_acl_entry(ACLEntry("room-2", "group:team-a", "viewer"))
        assert bus.check_access("room-1", "bob-user", "publish")
        report = group_ops.group_delete(ctx, ADMIN, "team-a")
        assert (report.members_removed, report.acl_entries_removed) == (1, 2)
        assert bus.get_group("team-a") is None
        assert not bus.check_access("room-1", "bob-user", "publish")
        assert bus.get_acl("room-1") == []


class TestAudit:
    def test_event_shape(self, world):
        ctx, _, bus = world
        report = group_ops.group_create(ctx, ADMIN, GroupCreateRequest("team-a", "acme", "Team"))
        group_ops.group_add_member(ctx, ADMIN, GroupMemberRequest("team-a", "bob-user"))
        created, added = _audit(bus)
        assert created.id == report.audit_event_id
        assert created.sender == "_system" and created.msg_type == "account_group_created"
        assert created.metadata == {
            "audit_version": 1,
            "account_id": "acme",
            "event": "account_group_created",
            "group_id": "team-a",
        }
        payload = json.loads(created.payload)
        assert set(payload) == {"event", "account_id", "actor", "at", "detail"}
        assert payload["detail"] == {"group_id": "team-a", "name": "Team"}
        assert added.metadata["user_id"] == "bob-user"
        assert json.loads(added.payload)["detail"] == {"group_id": "team-a", "user_id": "bob-user"}
        assert "schema_version" not in created.metadata

    def test_audit_failure_keeps_the_change_and_reports_it(self, world, monkeypatch):
        ctx, _, bus = world

        def boom(*_a, **_k):
            raise RuntimeError("audit down")

        monkeypatch.setattr(bus, "publish", boom)
        report = group_ops.group_create(ctx, ADMIN, GroupCreateRequest("team-a", "acme"))
        assert report.audit_event_id is None and "audit down" in (report.audit_error or "")
        assert bus.get_group("team-a") is not None

    def test_no_token_store_is_unavailable(self, world):
        _, _, bus = world
        bare = OperationContext(
            bus=bus, authz=ChannelAuthorizer(bus), token_store=None, allow_unauthenticated=False
        )
        with pytest.raises(OperationError) as exc:
            group_ops.group_list(bare, ADMIN)
        assert exc.value.kind == "unavailable"


@pytest.fixture()
def admin_api(tmp_path):
    store = TokenStore(str(tmp_path / "tokens.db"))
    store.create_token("alice-user", account_id="acme")
    store.create_token("bob-user", account_id="acme")
    store.create_token("zed-user", account_id="beta")
    bus = Bus(backend=MemoryBackend())
    admin = AdminServer(bus, port=0, token_store=store)
    info = admin.start()
    yield info.url, store, bus
    admin.stop()
    bus.close()


class TestRoutes:
    def test_full_lifecycle(self, admin_api):
        url, _, bus = admin_api
        http = HttpClient()
        created = http.post(
            f"{url}/api/groups", json={"group_id": "team-a", "account_id": "acme", "name": "T"}
        )
        assert created.status_code == 201
        assert created.json()["group"]["group_id"] == "team-a"
        assert "audit_event_id" in created.json()
        added = http.post(f"{url}/api/groups/team-a/members", json={"user_id": "bob-user"})
        assert added.status_code == 200 and added.json()["changed"] is True
        repeat = http.post(f"{url}/api/groups/team-a/members", json={"user_id": "bob-user"}).json()
        assert repeat["changed"] is False and "audit_event_id" not in repeat
        detail = http.get(f"{url}/api/groups/team-a").json()["group"]
        assert detail["members"] == ["bob-user"] and detail["member_count"] == 1
        listing = http.get(f"{url}/api/groups").json()["groups"]
        assert [g["group_id"] for g in listing] == ["team-a"]
        assert http.get(f"{url}/api/groups?account_id=beta").json()["groups"] == []
        removed = http.delete(f"{url}/api/groups/team-a/members/bob-user").json()
        assert removed["changed"] is True
        deleted = http.delete(f"{url}/api/groups/team-a")
        assert deleted.status_code == 200
        assert deleted.json()["members_removed"] == 0
        assert http.get(f"{url}/api/groups/team-a").status_code == 404
        assert [e.msg_type for e in _audit(bus)] == [
            "account_group_created",
            "account_group_member_added",
            "account_group_member_removed",
            "account_group_deleted",
        ]
        http.close()

    def test_errors(self, admin_api):
        url, _, _ = admin_api
        http = HttpClient()
        assert http.post(f"{url}/api/groups", json={"group_id": "Bad"}).status_code == 400
        body = {"group_id": "team-a", "account_id": "ghost-acct"}
        assert http.post(f"{url}/api/groups", json=body).status_code == 404
        ok = {"group_id": "team-a", "account_id": "acme"}
        assert http.post(f"{url}/api/groups", json=ok).status_code == 201
        assert http.post(f"{url}/api/groups", json=ok).status_code == 409
        cross = http.post(f"{url}/api/groups/team-a/members", json={"user_id": "zed-user"})
        assert cross.status_code == 403
        unknown_user = http.post(f"{url}/api/groups/team-a/members", json={"user_id": "ghost-user"})
        assert unknown_user.status_code == 404
        assert (
            http.post(
                f"{url}/api/groups/ghost-group/members", json={"user_id": "bob-user"}
            ).status_code
            == 404
        )
        assert http.delete(f"{url}/api/groups/ghost-group").status_code == 404
        assert (
            http.post(f"{url}/api/groups/team-a/members", json={"user_id": "Bad"}).status_code
            == 400
        )
        http.close()

    def test_cross_origin_mutations_are_refused(self, admin_api):
        url, _, bus = admin_api
        http = HttpClient()
        headers = {"Origin": "http://evil.example"}
        assert (
            http.post(
                f"{url}/api/groups",
                json={"group_id": "team-a", "account_id": "acme"},
                headers=headers,
            ).status_code
            == 403
        )
        assert bus.get_group("team-a") is None
        http.post(f"{url}/api/groups", json={"group_id": "team-a", "account_id": "acme"})
        assert (
            http.post(
                f"{url}/api/groups/team-a/members", json={"user_id": "bob-user"}, headers=headers
            ).status_code
            == 403
        )
        assert http.delete(f"{url}/api/groups/team-a", headers=headers).status_code == 403
        assert (
            http.delete(f"{url}/api/groups/team-a/members/bob-user", headers=headers).status_code
            == 403
        )
        assert bus.get_group("team-a") is not None
        http.close()

    def test_missing_token_store_is_503(self):
        bus = Bus(backend=MemoryBackend())
        admin = AdminServer(bus, port=0)
        info = admin.start()
        try:
            http = HttpClient()
            checks = (
                ("get", "/api/groups", None),
                ("post", "/api/groups", {"group_id": "team-a", "account_id": "acme"}),
                ("get", "/api/groups/team-a", None),
                ("delete", "/api/groups/team-a", None),
                ("post", "/api/groups/team-a/members", {"user_id": "bob-user"}),
                ("delete", "/api/groups/team-a/members/bob-user", None),
            )
            for method, path, body in checks:
                kwargs = {"json": body} if body is not None else {}
                assert getattr(http, method)(f"{info.url}{path}", **kwargs).status_code == 503, path
            http.close()
        finally:
            admin.stop()
            bus.close()

    def test_session_server_requires_login(self, tmp_path):
        store = TokenStore(str(tmp_path / "t.db"))
        store.create_token("alice-user", account_id="acme")
        bus = Bus(backend=MemoryBackend())
        admin = AdminServer(bus, port=0, token_store=store, auth_password="secret123")
        info = admin.start()
        try:
            http = HttpClient()
            assert http.get(f"{info.url}/api/groups").status_code == 401
            assert (
                http.post(
                    f"{info.url}/api/groups", json={"group_id": "team-a", "account_id": "acme"}
                ).status_code
                == 401
            )
            assert bus.get_group("team-a") is None
            http.close()
        finally:
            admin.stop()
            bus.close()


class TestMultiAccountMembership:
    """A user with tokens in several accounts may join a group of any of them."""

    def test_any_token_account_may_match(self, world):
        ctx, store, bus = world
        store.create_token("zed-user", account_id="acme")  # zed-user: beta and acme
        store.create_token("carol-user", account_id="gamma")
        group_ops.group_create(ctx, ADMIN, GroupCreateRequest("team-a", "acme"))
        group_ops.group_create(ctx, ADMIN, GroupCreateRequest("team-b", "beta"))
        group_ops.group_create(ctx, ADMIN, GroupCreateRequest("team-c", "gamma"))
        assert group_ops.group_add_member(ctx, ADMIN, GroupMemberRequest("team-a", "zed-user"))
        assert group_ops.group_add_member(ctx, ADMIN, GroupMemberRequest("team-b", "zed-user"))
        with pytest.raises(OperationError) as exc:
            group_ops.group_add_member(ctx, ADMIN, GroupMemberRequest("team-c", "zed-user"))
        assert exc.value.kind == "forbidden"
        assert bus.list_user_groups("zed-user") == ["team-a", "team-b"]


class TestBackendWithoutGroups:
    """Maildir has no ACLs and so no GroupStore: every group call is 503."""

    @pytest.fixture()
    def maildir(self, tmp_path):
        from mansio.backends import MaildirBackend

        store = TokenStore(str(tmp_path / "t.db"))
        store.create_token("alice-user", account_id="acme")
        bus = Bus(backend=MaildirBackend(str(tmp_path / "mail")))
        yield bus, store
        bus.close()

    def test_operations_are_unavailable(self, maildir):
        bus, store = maildir
        ctx = OperationContext(
            bus=bus, authz=ChannelAuthorizer(bus), token_store=store, allow_unauthenticated=False
        )
        calls = (
            lambda: group_ops.group_list(ctx, ADMIN),
            lambda: group_ops.group_get(ctx, ADMIN, "team-a"),
            lambda: group_ops.group_create(ctx, ADMIN, GroupCreateRequest("team-a", "acme")),
            lambda: group_ops.group_delete(ctx, ADMIN, "team-a"),
            lambda: group_ops.group_add_member(
                ctx, ADMIN, GroupMemberRequest("team-a", "alice-user")
            ),
            lambda: group_ops.group_remove_member(ctx, ADMIN, "team-a", "alice-user"),
        )
        for call in calls:
            with pytest.raises(OperationError) as exc:
                call()
            assert exc.value.kind == "unavailable"

    def test_routes_answer_503(self, maildir):
        bus, store = maildir
        admin = AdminServer(bus, port=0, token_store=store)
        info = admin.start()
        try:
            http = HttpClient()
            checks = (
                ("get", "/api/groups", None),
                ("get", "/api/groups/team-a", None),
                ("post", "/api/groups", {"group_id": "team-a", "account_id": "acme"}),
                ("delete", "/api/groups/team-a", None),
                ("post", "/api/groups/team-a/members", {"user_id": "alice-user"}),
                ("delete", "/api/groups/team-a/members/alice-user", None),
            )
            for method, path, body in checks:
                kwargs = {"json": body} if body is not None else {}
                response = getattr(http, method)(f"{info.url}{path}", **kwargs)
                assert response.status_code == 503, (method, path)
                assert response.json()["error"] == "Service Unavailable"
            http.close()
        finally:
            admin.stop()


class TestInvalidIdsOverHttp:
    def test_get_and_delete_reject_a_bad_group_id(self, admin_api):
        url, _, _ = admin_api
        http = HttpClient()
        assert http.get(f"{url}/api/groups/Bad_Id").status_code == 400
        assert http.delete(f"{url}/api/groups/Bad_Id").status_code == 400
        assert http.get(f"{url}/api/groups?account_id=Bad_Id").status_code == 400
        assert http.delete(f"{url}/api/groups/team-a/members/Bad_Id").status_code == 400
        assert http.delete(f"{url}/api/groups/Bad_Id/members/bob-user").status_code == 400
        http.close()


class TestDeleteCountsOrphanEntries:
    def _orphan(self, bus, channel: str, group_id: str) -> None:
        """Store a ``group:<id>`` entry for a channel that has no metadata row."""
        backend = bus._backend
        if isinstance(backend, SQLiteBackend):
            with backend._lock:
                # Foreign keys are enforced, so an orphan can only exist in a
                # database written without them; simulate that one insert.
                backend._conn.execute("PRAGMA foreign_keys = OFF")
                backend._conn.execute(
                    "INSERT INTO channel_acl (channel, user_id, permission, granted_at) "
                    "VALUES (?, ?, 'member', '')",
                    (channel, f"group:{group_id}"),
                )
                backend._conn.commit()
                backend._conn.execute("PRAGMA foreign_keys = ON")
        else:
            bus.add_acl_entry(ACLEntry(channel, f"group:{group_id}", "member"))

    def test_count_includes_entries_of_channels_without_metadata(self, world):
        ctx, _, bus = world
        group_ops.group_create(ctx, ADMIN, GroupCreateRequest("team-a", "acme"))
        bus.create_channel("room-1", "alice-user", visibility="private")
        bus.add_acl_entry(ACLEntry("room-1", "group:team-a", "member"))
        self._orphan(bus, "ghost-channel", "team-a")
        assert bus.count_group_acl_entries("team-a") == 2
        report = group_ops.group_delete(ctx, ADMIN, "team-a")
        assert report.acl_entries_removed == 2
        assert bus.count_group_acl_entries("team-a") == 0

    def test_other_groups_entries_are_not_counted(self, world):
        ctx, _, bus = world
        group_ops.group_create(ctx, ADMIN, GroupCreateRequest("team-a", "acme"))
        group_ops.group_create(ctx, ADMIN, GroupCreateRequest("team-b", "acme"))
        bus.create_channel("room-1", "alice-user", visibility="private")
        bus.add_acl_entry(ACLEntry("room-1", "group:team-b", "member"))
        bus.add_acl_entry(ACLEntry("room-1", "bob-user", "member"))
        assert group_ops.group_delete(ctx, ADMIN, "team-a").acl_entries_removed == 0
        assert bus.count_group_acl_entries("team-b") == 1


class TestActor:
    """An admin session has no user id, so the actor is the principal kind."""

    def test_created_by_and_audit_actor_for_an_admin_session(self, world):
        ctx, _, bus = world
        group_ops.group_create(ctx, ADMIN, GroupCreateRequest("team-a", "acme"))
        group = bus.get_group("team-a")
        assert group is not None and group.created_by == "admin"
        event = _audit(bus)[0]
        assert json.loads(event.payload)["actor"] == "admin"
        assert group_ops.group_get(ctx, ADMIN, "team-a")["created_by"] == "admin"

    def test_no_auth_principal_is_named(self, world):
        ctx, store, bus = world
        open_ctx = OperationContext(
            bus=bus, authz=ChannelAuthorizer(bus), token_store=store, allow_unauthenticated=True
        )
        group_ops.group_create(open_ctx, Principal.no_auth(), GroupCreateRequest("team-a", "acme"))
        group = bus.get_group("team-a")
        assert group is not None and group.created_by == "no_auth"
        assert json.loads(_audit(bus)[0].payload)["actor"] == "no_auth"
