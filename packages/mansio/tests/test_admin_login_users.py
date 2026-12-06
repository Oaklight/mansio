"""Identity M1: AdminUser login, root bootstrap, password change, audit actor."""

from __future__ import annotations

import json
import uuid

import pytest
from mansio._vendor.httpclient import Client as HttpClient
from mansio.admin.server import AdminServer
from mansio.admin_user_store import (
    check_password_policy,
    hash_password,
    verify_password,
)
from mansio.backends import MemoryBackend
from mansio.bus import Bus
from mansio.operations import accounts as account_ops
from mansio.principal import Principal, PrincipalKind
from mansio.token_store import TokenStore

ROOT_PASSWORD = "secret123"
# Generated per run: no credential-shaped literal for secret scanners to flag.
REQUEST_PASSWORD = f"req-{uuid.uuid4().hex}"


@pytest.fixture(autouse=True)
def _fresh_denials():
    account_ops._DENIAL_AUDITS.clear()
    yield
    account_ops._DENIAL_AUDITS.clear()


@pytest.fixture()
def store(tmp_path):
    return TokenStore(str(tmp_path / "t.db"))


class TestPasswords:
    def test_hash_format_and_verify(self):
        stored = hash_password("correct horse")
        assert stored.startswith("scrypt$16384$8$1$")
        assert "correct horse" not in stored
        assert verify_password("correct horse", stored)
        assert not verify_password("wrong", stored)
        assert hash_password("correct horse") != stored  # random salt

    @pytest.mark.parametrize("stored", ["", "plain", "scrypt$x$8$1$aa$bb", "md5$1$1$1$aa$bb"])
    def test_malformed_hash_never_verifies(self, stored):
        assert verify_password("anything", stored) is False

    def test_policy(self):
        check_password_policy("longenough")
        for bad in ("short", "x" * 257):
            with pytest.raises(ValueError):
                check_password_policy(bad)


class TestStore:
    def test_bootstrap_is_idempotent_and_database_authoritative(self, store):
        assert store.bootstrap_root(ROOT_PASSWORD) is True
        assert store.bootstrap_root("a-different-password") is False
        assert [u["username"] for u in store.list_admin_users()] == ["root"]
        assert store.verify_admin_login("root", ROOT_PASSWORD) is not None
        assert store.verify_admin_login("root", "a-different-password") is None

    def test_bootstrap_only_when_the_table_is_empty(self, store):
        store.create_token("agent-one", account_id="acme")
        store.create_admin_user("alice", "alice-password", account_id="acme")
        assert store.bootstrap_root(ROOT_PASSWORD) is False
        assert not store.has_root_admin()

    def test_no_plaintext_or_hash_is_returned(self, store):
        store.bootstrap_root(ROOT_PASSWORD)
        for user in store.list_admin_users():
            assert "password_hash" not in user and ROOT_PASSWORD not in json.dumps(user)
        stored = store._conn().execute("SELECT password_hash FROM admin_users").fetchone()[0]
        assert stored.startswith("scrypt$") and ROOT_PASSWORD not in stored

    def test_login_records_last_login_and_rejects_bad_credentials(self, store):
        store.bootstrap_root(ROOT_PASSWORD)
        assert store.get_admin_user_by_username("root")["last_login_at"] is None
        assert store.verify_admin_login("root", ROOT_PASSWORD)["last_login_at"] is not None
        assert store.verify_admin_login("root", "nope") is None
        assert store.verify_admin_login("ghost", ROOT_PASSWORD) is None

    def test_create_rules(self, store):
        store.create_token("agent-one", account_id="acme")
        user = store.create_admin_user("alice", "alice-password", account_id="acme")
        assert (user["role"], user["account_id"], user["state"]) == ("admin", "acme", "active")
        with pytest.raises(ValueError, match="taken"):
            store.create_admin_user("alice", "alice-password", account_id="acme")
        with pytest.raises(ValueError):
            store.create_admin_user("bob", "bob-password")  # admin needs an account
        with pytest.raises(ValueError):
            store.create_admin_user("bob", "bob-password", role="root", account_id="acme")
        with pytest.raises(ValueError):
            store.create_admin_user("Bad Name", "bob-password", account_id="acme")
        with pytest.raises(ValueError):
            store.create_admin_user("carol", "short", account_id="acme")

    def test_disabled_user_cannot_log_in_and_root_cannot_be_disabled(self, store):
        store.bootstrap_root(ROOT_PASSWORD)
        store.create_token("agent-one", account_id="acme")
        user = store.create_admin_user("alice", "alice-password", account_id="acme")
        outcome = store.set_admin_state(user["id"], "disabled")
        assert outcome is not None and outcome[1] is True
        assert store.verify_admin_login("alice", "alice-password") is None
        again = store.set_admin_state(user["id"], "disabled")
        assert again is not None and again[1] is False
        root = store.get_admin_user_by_username("root")
        with pytest.raises(ValueError):
            store.set_admin_state(root["id"], "disabled")
        assert store.set_admin_state("nonexistent", "active") is None

    def test_password_change_invalidates_the_old_one(self, store):
        store.bootstrap_root(ROOT_PASSWORD)
        root = store.get_admin_user_by_username("root")
        assert store.set_admin_password(root["id"], "brand-new-password")
        assert store.verify_admin_login("root", ROOT_PASSWORD) is None
        assert store.verify_admin_login("root", "brand-new-password") is not None
        assert store.set_admin_password("nonexistent", "brand-new-password") is False


class TestPrincipal:
    def test_admin_user_principal(self):
        root = Principal.admin_user("u1")
        assert root.kind is PrincipalKind.ADMIN_USER and root.is_root_admin
        assert root.user_id is None and root.account_id is None and root.actor == "u1"
        assert not root.is_privileged  # gated explicitly, never by "privileged"
        admin = Principal.admin_user("u2", "acme")
        assert not admin.is_root_admin and admin.is_account_admin and admin.account_id == "acme"
        assert Principal.admin().actor == "admin"
        assert Principal.user("agent-one").actor == "agent-one"


def _audit(bus, msg_type=None):
    return bus.query("_system:audit", msg_type=msg_type, limit=100)


@pytest.fixture()
def server(tmp_path):
    store = TokenStore(str(tmp_path / "t.db"))
    store.create_token("agent-one", account_id="acme")
    store.create_token("agent-two", account_id="beta")
    bus = Bus(backend=MemoryBackend())
    admin = AdminServer(bus, port=0, auth_password=ROOT_PASSWORD, token_store=store)
    info = admin.start()
    yield info.url, store, bus, admin
    admin.stop()
    bus.close()


def _login(url, username=None, password=ROOT_PASSWORD):
    http = HttpClient()
    body = {"password": password}
    if username is not None:
        body["username"] = username
    return http, http.post(f"{url}/api/login", json=body)


def _make_user(url, root_http, username="alice", account_id="acme", password="alice-password"):
    response = root_http.post(
        f"{url}/api/admin-users",
        json={"username": username, "password": password, "account_id": account_id},
    )
    assert response.status_code == 201, response.text
    return response.json()["user"]


class TestLogin:
    def test_password_only_login_is_root(self, server):
        url, store, _, _ = server
        http, response = _login(url)
        assert response.status_code == 200
        assert response.json()["user"]["username"] == "root"
        me = http.get(f"{url}/api/me").json()["user"]
        assert (me["username"], me["role"], me["legacy"]) == ("root", "root", False)
        assert me["account_id"] is None
        http.close()

    def test_username_and_password_login(self, server):
        url, _, _, _ = server
        http, response = _login(url, "root")
        assert response.status_code == 200
        http.close()

    def test_wrong_password_is_401_and_audited(self, server):
        url, _, bus, _ = server
        http, response = _login(url, "root", "wrong-password")
        assert response.status_code == 401
        assert http.get(f"{url}/api/me").status_code == 401
        account_ops.flush_denial_audits()
        events = _audit(bus, "admin_user_login_denied")
        assert len(events) == 1
        assert events[0].metadata["username"] == "root"
        assert "wrong-password" not in events[0].payload
        assert json.loads(events[0].payload)["actor"] is None
        http.close()

    def test_unknown_user_is_401_and_repeats_coalesce(self, server):
        url, _, bus, _ = server
        for _ in range(4):
            http, response = _login(url, "ghost-user", "whatever-password")
            assert response.status_code == 401
            http.close()
        account_ops.flush_denial_audits()
        events = _audit(bus, "admin_user_login_denied")
        assert len(events) == 1 and events[0].metadata["username"] == "ghost-user"

    def test_malformed_login_json_is_400_not_500(self, server):
        url, _, _, _ = server
        http = HttpClient()
        response = http.post(
            f"{url}/api/login", data=b"{not json", headers={"Content-Type": "application/json"}
        )
        assert response.status_code == 400
        assert http.post(f"{url}/api/login", json=["x"]).status_code == 400
        http.close()

    def test_login_is_rate_limited_after_repeated_failures(self, server):
        url, _, _, _ = server
        statuses = []
        for _ in range(8):
            http, response = _login(url, "root", "wrong-password")
            statuses.append(response.status_code)
            http.close()
        assert statuses[:5] == [401] * 5 and 429 in statuses[5:]

    def test_unauthenticated_requests_stay_401(self, server):
        url, _, _, _ = server
        http = HttpClient()
        for path in ("/api/me", "/api/admin-users", "/api/stats"):
            assert http.get(f"{url}{path}").status_code == 401
        http.close()

    def test_configured_password_is_ignored_once_a_root_exists(self, tmp_path):
        store = TokenStore(str(tmp_path / "t.db"))
        bus = Bus(backend=MemoryBackend())
        first = AdminServer(bus, port=0, auth_password="first-password", token_store=store)
        first.stop()
        second = AdminServer(bus, port=0, auth_password="second-password", token_store=store)
        info = second.start()
        try:
            http, old = _login(info.url, password="first-password")
            assert old.status_code == 200
            http.close()
            http, new = _login(info.url, password="second-password")
            assert new.status_code == 401
            http.close()
        finally:
            second.stop()
            bus.close()

    def test_legacy_login_without_a_token_store(self):
        bus = Bus(backend=MemoryBackend())
        admin = AdminServer(bus, port=0, auth_password=ROOT_PASSWORD)
        info = admin.start()
        try:
            http, response = _login(info.url)
            assert response.status_code == 200 and "user" not in response.json()
            me = http.get(f"{info.url}/api/me").json()["user"]
            assert me["legacy"] is True and me["role"] == "root" and me["id"] is None
            http.close()
            http, bad = _login(info.url, password="wrong")
            assert bad.status_code == 401
            http.close()
        finally:
            admin.stop()
            bus.close()


class TestAccountBoundAdmin:
    def test_root_creates_a_user_who_can_log_in(self, server):
        url, _, _, _ = server
        root, _ = _login(url)
        user = _make_user(url, root)
        assert user["role"] == "admin" and user["account_id"] == "acme"
        assert "password_hash" not in user
        alice, response = _login(url, "alice", "alice-password")
        assert response.status_code == 200
        me = alice.get(f"{url}/api/me").json()["user"]
        assert (me["username"], me["role"], me["account_id"]) == ("alice", "admin", "acme")
        root.close()
        alice.close()

    def test_account_bound_admin_cannot_act_outside_its_account(self, server):
        url, _, _, _ = server
        root, _ = _login(url)
        _make_user(url, root)
        alice, _ = _login(url, "alice", "alice-password")
        own = alice.get(f"{url}/api/accounts/acme")
        assert own.status_code == 200 and own.json()["account"]["account_id"] == "acme"
        assert alice.get(f"{url}/api/accounts/beta").status_code == 403
        listing = alice.get(f"{url}/api/accounts").json()["accounts"]
        assert [a["account_id"] for a in listing] == ["acme"]
        root_listing = root.get(f"{url}/api/accounts").json()["accounts"]
        assert {a["account_id"] for a in root_listing} == {"acme", "beta"}
        for method, path, body in (
            ("get", "/api/stats", None),
            ("get", "/api/channels", None),
            ("get", "/api/users", None),
            ("get", "/api/admin-users", None),
            ("post", "/api/accounts/acme/disable", {}),
            ("post", "/api/accounts/acme/quota", {"max_tokens": 1}),
            (
                "post",
                "/api/admin-users",
                {"username": "mallory", "password": REQUEST_PASSWORD, "account_id": "acme"},
            ),
            ("post", "/api/groups", {"group_id": "team-a", "account_id": "acme"}),
        ):
            kwargs = {"json": body} if body is not None else {}
            assert getattr(alice, method)(f"{url}{path}", **kwargs).status_code == 403, path
        root.close()
        alice.close()

    def test_create_validation(self, server):
        url, _, _, _ = server
        root, _ = _login(url)
        post = lambda body: root.post(f"{url}/api/admin-users", json=body).status_code  # noqa: E731
        assert (
            post({"username": "alice", "password": "alice-password", "account_id": "ghost-acct"})
            == 404
        )
        assert post({"username": "alice", "password": "alice-password"}) == 404  # no account
        assert post({"username": "alice", "password": "short", "account_id": "acme"}) == 400
        assert (
            post({"username": "Bad Name", "password": "alice-password", "account_id": "acme"})
            == 400
        )
        assert (
            post(
                {
                    "username": "boss",
                    "password": "boss-password",
                    "account_id": "acme",
                    "role": "root",
                }
            )
            == 400
        )
        assert (
            post({"username": "alice", "password": "alice-password", "account_id": "acme"}) == 201
        )
        assert (
            post({"username": "alice", "password": "alice-password", "account_id": "acme"}) == 409
        )
        root.close()

    def test_disabled_user_cannot_log_in_and_loses_its_session(self, server):
        url, _, _, _ = server
        root, _ = _login(url)
        user = _make_user(url, root)
        alice, _ = _login(url, "alice", "alice-password")
        assert alice.get(f"{url}/api/me").status_code == 200
        disabled = root.patch(f"{url}/api/admin-users/{user['id']}", json={"state": "disabled"})
        assert disabled.status_code == 200 and disabled.json()["changed"] is True
        assert alice.get(f"{url}/api/me").status_code == 401
        retry, response = _login(url, "alice", "alice-password")
        assert response.status_code == 401
        repeat = root.patch(
            f"{url}/api/admin-users/{user['id']}", json={"state": "disabled"}
        ).json()
        assert repeat["changed"] is False and "audit_event_id" not in repeat
        root.patch(f"{url}/api/admin-users/{user['id']}", json={"state": "active"})
        again, ok = _login(url, "alice", "alice-password")
        assert ok.status_code == 200
        for client in (root, alice, retry, again):
            client.close()

    def test_a_state_change_outside_the_route_still_ends_the_session(self, server):
        """The session is re-read on every request, not only when PATCH revokes it."""
        url, store, _, _ = server
        root, _ = _login(url)
        user = _make_user(url, root)
        alice, _ = _login(url, "alice", "alice-password")
        assert alice.get(f"{url}/api/me").status_code == 200
        store.set_admin_state(user["id"], "disabled")
        assert alice.get(f"{url}/api/me").status_code == 401
        store.set_admin_state(user["id"], "active")
        assert alice.get(f"{url}/api/me").status_code == 401  # the session was revoked
        for client in (root, alice):
            client.close()

    def test_root_cannot_be_disabled(self, server):
        url, store, _, _ = server
        root, _ = _login(url)
        root_id = store.get_admin_user_by_username("root")["id"]
        assert (
            root.patch(f"{url}/api/admin-users/{root_id}", json={"state": "disabled"}).status_code
            == 400
        )
        assert (
            root.patch(f"{url}/api/admin-users/ghost", json={"state": "disabled"}).status_code
            == 404
        )
        assert (
            root.patch(f"{url}/api/admin-users/{root_id}", json={"role": "admin"}).status_code
            == 400
        )
        root.close()


class TestPasswordChange:
    def test_self_change_needs_the_current_password(self, server):
        url, store, _, _ = server
        root, _ = _login(url)
        user = _make_user(url, root)
        alice, _ = _login(url, "alice", "alice-password")
        path = f"{url}/api/admin-users/{user['id']}/password"
        assert alice.post(path, json={"new_password": "new-password-1"}).status_code == 403
        assert (
            alice.post(
                path, json={"new_password": "new-password-1", "current_password": "wrong"}
            ).status_code
            == 403
        )
        assert (
            alice.post(
                path, json={"new_password": "short", "current_password": "alice-password"}
            ).status_code
            == 400
        )
        ok = alice.post(
            path, json={"new_password": "new-password-1", "current_password": "alice-password"}
        )
        assert ok.status_code == 200 and ok.json()["user_id"] == user["id"]
        assert alice.get(f"{url}/api/me").status_code == 200  # the caller keeps its session
        stale, old = _login(url, "alice", "alice-password")
        assert old.status_code == 401
        fresh, new = _login(url, "alice", "new-password-1")
        assert new.status_code == 200
        for client in (root, alice, stale, fresh):
            client.close()

    def test_password_change_ends_the_other_sessions(self, server):
        url, _, _, _ = server
        root, _ = _login(url)
        user = _make_user(url, root)
        first, _ = _login(url, "alice", "alice-password")
        second, _ = _login(url, "alice", "alice-password")
        path = f"{url}/api/admin-users/{user['id']}/password"
        assert (
            first.post(
                path, json={"new_password": "new-password-1", "current_password": "alice-password"}
            ).status_code
            == 200
        )
        assert first.get(f"{url}/api/me").status_code == 200
        assert second.get(f"{url}/api/me").status_code == 401
        for client in (root, first, second):
            client.close()

    def test_root_sets_another_users_password_without_the_current_one(self, server):
        url, _, _, _ = server
        root, _ = _login(url)
        user = _make_user(url, root)
        reset = root.post(
            f"{url}/api/admin-users/{user['id']}/password",
            json={"new_password": "reset-password-1"},
        )
        assert reset.status_code == 200
        client, ok = _login(url, "alice", "reset-password-1")
        assert ok.status_code == 200
        client.close()
        root.close()

    def test_a_user_cannot_change_someone_elses_password(self, server):
        url, store, _, _ = server
        root, _ = _login(url)
        user = _make_user(url, root)
        _make_user(url, root, "bob", "beta", "bob-password1")
        alice, _ = _login(url, "alice", "alice-password")
        root_id = store.get_admin_user_by_username("root")["id"]
        for target in (root_id, store.get_admin_user_by_username("bob")["id"]):
            body = {"new_password": "hijack-password", "current_password": "alice-password"}
            assert (
                alice.post(f"{url}/api/admin-users/{target}/password", json=body).status_code == 403
            )
        assert user["id"]
        assert store.verify_admin_login("root", ROOT_PASSWORD) is not None
        root.close()
        alice.close()

    def test_root_changes_its_own_password(self, server):
        url, store, _, _ = server
        root, _ = _login(url)
        root_id = store.get_admin_user_by_username("root")["id"]
        path = f"{url}/api/admin-users/{root_id}/password"
        assert root.post(path, json={"new_password": "root-new-password"}).status_code == 403
        ok = root.post(
            path, json={"new_password": "root-new-password", "current_password": ROOT_PASSWORD}
        )
        assert ok.status_code == 200
        fresh, response = _login(url, password="root-new-password")
        assert response.status_code == 200
        old, rejected = _login(url)
        assert rejected.status_code == 401
        for client in (root, fresh, old):
            client.close()

    def test_wrong_current_password_counts_toward_the_rate_limit(self, server):
        url, _, _, _ = server
        root, _ = _login(url)
        user = _make_user(url, root)
        alice, _ = _login(url, "alice", "alice-password")
        path = f"{url}/api/admin-users/{user['id']}/password"
        statuses = [
            alice.post(
                path, json={"new_password": "new-password-1", "current_password": "bad"}
            ).status_code
            for _ in range(8)
        ]
        assert statuses[:5] == [403] * 5 and 429 in statuses[5:]
        root.close()
        alice.close()


class TestAuditActor:
    def test_changes_record_the_admin_user_id_and_never_a_secret(self, server):
        url, store, bus, _ = server
        root, _ = _login(url)
        root_id = store.get_admin_user_by_username("root")["id"]
        user = _make_user(url, root)
        root.patch(f"{url}/api/admin-users/{user['id']}", json={"state": "disabled"})
        root.post(
            f"{url}/api/admin-users/{user['id']}/password",
            json={"new_password": "reset-password-1"},
        )
        root.post(f"{url}/api/groups", json={"group_id": "team-a", "account_id": "acme"})
        root.post(f"{url}/api/accounts/acme/disable", json={"reason": "hold"})
        events = {e.msg_type: e for e in _audit(bus)}
        for name in (
            "admin_user_created",
            "admin_user_updated",
            "admin_user_password_changed",
            "account_group_created",
            "account_disabled",
        ):
            payload = json.loads(events[name].payload)
            assert payload["actor"] == root_id, name
            assert events[name].metadata["audit_version"] == 1
            assert "schema_version" not in events[name].metadata
        everything = json.dumps([e.payload for e in _audit(bus)])
        for secret in ("alice-password", "reset-password-1", ROOT_PASSWORD, "scrypt$"):
            assert secret not in everything
        assert json.loads(events["admin_user_password_changed"].payload)["detail"]["self"] is False
        assert bus.get_group("team-a").created_by == root_id
        root.close()

    def test_admin_user_event_is_attributed_to_the_account(self, server):
        url, _, bus, _ = server
        root, _ = _login(url)
        _make_user(url, root)
        created = _audit(bus, "admin_user_created")[0]
        assert created.metadata["account_id"] == "acme"
        root.close()


class TestMutationGuards:
    def test_cross_origin_changes_are_refused(self, server):
        url, store, _, _ = server
        root, _ = _login(url)
        user = _make_user(url, root)
        headers = {"Origin": "http://evil.example"}
        body = {"username": "mal", "password": REQUEST_PASSWORD, "account_id": "acme"}
        assert root.post(f"{url}/api/admin-users", json=body, headers=headers).status_code == 403
        assert (
            root.patch(
                f"{url}/api/admin-users/{user['id']}", json={"state": "disabled"}, headers=headers
            ).status_code
            == 403
        )
        assert (
            root.post(
                f"{url}/api/admin-users/{user['id']}/password",
                json={"new_password": "reset-password-1"},
                headers=headers,
            ).status_code
            == 403
        )
        assert store.get_admin_user_by_username("mal") is None
        assert store.get_admin_user(user["id"])["state"] == "active"
        root.close()

    def test_no_token_store_is_503(self):
        bus = Bus(backend=MemoryBackend())
        admin = AdminServer(bus, port=0, auth_password=ROOT_PASSWORD)
        info = admin.start()
        try:
            http, _ = _login(info.url)
            assert http.get(f"{info.url}/api/admin-users").status_code == 503
            assert (
                http.post(f"{info.url}/api/admin-users", json={"username": "alice"}).status_code
                == 503
            )
            assert (
                http.patch(f"{info.url}/api/admin-users/x", json={"state": "active"}).status_code
                == 503
            )
            http.close()
        finally:
            admin.stop()
            bus.close()

    def test_bad_bodies_are_400(self, server):
        url, _, _, _ = server
        root, _ = _login(url)
        assert root.post(f"{url}/api/admin-users", json={}).status_code == 400
        assert (
            root.post(f"{url}/api/admin-users", json={"username": 5, "password": "x"}).status_code
            == 400
        )
        assert root.patch(f"{url}/api/admin-users/x", json={"state": "banned"}).status_code == 400
        assert root.post(f"{url}/api/admin-users/x/password", json={}).status_code == 400
        root.close()


class TestAccountAdminIsFailClosed:
    """An account-bound admin user reaches only its own account's token routes."""

    @pytest.fixture()
    def world(self, server):
        url, store, bus, _ = server
        root, _ = _login(url)
        _make_user(url, root)
        alice, _ = _login(url, "alice", "alice-password")
        beta_token = next(t for t in store.list_tokens() if t["account_id"] == "beta")
        yield url, store, bus, alice, beta_token["id"]
        root.close()
        alice.close()

    DENIED = [
        ("get", "/api/users", None, 403),
        ("get", "/api/users/agent-two", None, 403),
        ("delete", "/api/users/agent-two", None, 403),
        ("post", "/api/users", {"user_id": "newbie-user"}, 403),
        ("post", "/api/users/agent-two/deprovision", {}, 403),
        ("get", "/api/prefixes", None, 403),
        ("post", "/api/prefixes", {"prefix": "evil"}, 403),
        (
            "post",
            "/api/messages",
            {"channel": "general", "sender": "agent-two", "payload": "hi"},
            403,
        ),
        ("get", "/api/stats", None, 403),
        ("get", "/api/channels", None, 403),
        ("get", "/api/config", None, 403),
        ("get", "/api/system", None, 403),
        ("post", "/api/groups", {"group_id": "team-a", "account_id": "acme"}, 403),
        ("get", "/api/admin-users", None, 403),
        ("post", "/api/accounts/acme/disable", {}, 403),
        ("post", "/api/tokens", {"supertoken": True}, 403),
        ("post", "/api/tokens", {"user_id": "agent-two"}, 403),
        ("get", "/api/tokens?account_id=beta", None, 403),
        ("get", "/api/users/agent-two/tokens", None, 403),
        ("post", "/api/users/agent-two/tokens", {}, 403),
        ("get", "/api/accounts/beta", None, 403),
        # a user id with no tokens is claimable only by root (no existence oracle)
        ("post", "/api/tokens", {"user_id": "ghost-user"}, 403),
        ("post", "/api/users/ghost-user/tokens", {}, 403),
        ("get", "/api/users/ghost-user/tokens", None, 403),
        # every other admin write route is closed by default
        (
            "post",
            "/api/admin-users",
            {"username": "mallory", "password": REQUEST_PASSWORD, "account_id": "acme"},
            403,
        ),
        ("patch", "/api/admin-users/xyz", {"state": "disabled"}, 403),
        ("post", "/api/accounts/acme/enable", {}, 403),
        ("post", "/api/accounts/acme/quota", {"max_tokens": 1}, 403),
        ("delete", "/api/prefixes/evil", None, 403),
        ("patch", "/api/config", {"values": {}}, 403),
    ]

    @pytest.mark.parametrize(("method", "path", "body", "status"), DENIED)
    def test_denied(self, world, method, path, body, status):
        url, store, bus, alice, _ = world
        before = (len(store.list_tokens()), len(store.list_users()))
        kwargs = {"json": body} if body is not None else {}
        assert getattr(alice, method)(f"{url}{path}", **kwargs).status_code == status
        assert (len(store.list_tokens()), len(store.list_users())) == before
        assert bus.query("general", limit=5) == []

    def test_another_accounts_token_is_not_found(self, world):
        url, store, _, alice, beta_id = world
        assert alice.delete(f"{url}/api/tokens/{beta_id}").status_code == 404
        assert alice.post(f"{url}/api/tokens/{beta_id}/rotate").status_code == 404
        assert any(t["id"] == beta_id for t in store.list_tokens())

    def test_own_account_token_management_works_and_stays_in_the_account(self, world):
        url, store, _, alice, _ = world
        listing = alice.get(f"{url}/api/tokens").json()["tokens"]
        assert {t["account_id"] for t in listing} == {"acme"}
        assert alice.post(f"{url}/api/tokens", json={"user_id": "agent-new"}).status_code == 403
        created = alice.post(f"{url}/api/tokens", json={"user_id": "agent-one"})
        assert created.status_code == 201
        assert created.json()["token"]["account_id"] == "acme"
        own = alice.post(f"{url}/api/users/agent-one/tokens", json={})
        assert own.status_code == 201 and own.json()["token"]["account_id"] == "acme"
        token_id = created.json()["token"]["id"]
        assert alice.post(f"{url}/api/tokens/{token_id}/rotate").status_code == 200
        assert alice.delete(f"{url}/api/tokens/{token_id}").status_code == 200
        assert not any(t["user_id"] is None for t in store.list_tokens())  # no supertoken

    def test_a_revoked_users_id_cannot_be_claimed_by_an_account_admin(self, world):
        url, store, _, alice, _ = world
        assert store.delete_user("agent-one") == 1  # root revoked every token of agent-one
        assert alice.post(f"{url}/api/tokens", json={"user_id": "agent-one"}).status_code == 403
        assert alice.post(f"{url}/api/users/agent-one/tokens", json={}).status_code == 403
        assert store.list_user_tokens("agent-one") == []

    def test_missing_and_foreign_users_answer_the_same(self, world):
        url, _, _, alice, _ = world
        missing = alice.get(f"{url}/api/users/nobody-here/tokens")
        foreign = alice.get(f"{url}/api/users/agent-two/tokens")
        assert (missing.status_code, missing.json()) == (foreign.status_code, foreign.json())

    def test_disabled_account_admin_is_read_only(self, world):
        url, store, _, alice, _ = world
        store.set_account_state("acme", "disabled", actor="root")
        assert alice.get(f"{url}/api/me").status_code == 200
        assert alice.get(f"{url}/api/tokens").status_code == 200
        before = len(store.list_tokens())
        denied = alice.post(f"{url}/api/tokens", json={"user_id": "agent-one"})
        assert denied.status_code == 403 and "read-only" in denied.json()["message"]
        assert len(store.list_tokens()) == before
        store.set_account_state("acme", "active", actor="root")
        assert alice.post(f"{url}/api/tokens", json={"user_id": "agent-one"}).status_code == 201

    def test_head_is_treated_as_get(self):
        from mansio.admin.routes._scope import account_admin_may_call

        assert account_admin_may_call("HEAD", "/api/me")
        assert account_admin_may_call("HEAD", "/api/tokens")
        assert not account_admin_may_call("HEAD", "/api/stats")
        assert not account_admin_may_call("DELETE", "/api/me")

    def test_quota_denial_audit_names_the_admin_user(self, world):
        url, store, bus, alice, _ = world
        assert store.set_account_quotas("acme", {"max_tokens": 1}) is not None
        denied = alice.post(f"{url}/api/tokens", json={"user_id": "agent-one"})
        assert denied.status_code == 403 and denied.json()["error"] != ""
        account_ops.flush_denial_audits()
        event = _audit(bus, "account_quota_denied")[0]
        alice_id = store.get_admin_user_by_username("alice")["id"]
        assert json.loads(event.payload)["actor"] == alice_id

    def test_root_is_not_scoped(self, server):
        url, _, _, _ = server
        root, _ = _login(url)
        assert {t["account_id"] for t in root.get(f"{url}/api/tokens").json()["tokens"]} == {
            "acme",
            "beta",
        }
        assert root.post(f"{url}/api/tokens", json={"supertoken": True}).status_code == 201
        assert root.get(f"{url}/api/users").status_code == 200
        root.close()
