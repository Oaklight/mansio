"""Identity M2: account keys (``act-``), the token_manage scope and its admin routes."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import urllib.error
import urllib.request
import uuid

import pytest
from mansio import MansioServer
from mansio._vendor.httpclient import Client as HttpClient
from mansio.account_key_store import MAX_ACTIVE_KEYS
from mansio.adapters import HttpAdapter
from mansio.admin.server import AdminServer
from mansio.backends import MemoryBackend
from mansio.bus import Bus
from mansio.operations import accounts as account_ops
from mansio.principal import Principal, PrincipalKind
from mansio.token_store import TokenStore


@pytest.fixture(autouse=True)
def _fresh_denials():
    account_ops._DENIAL_AUDITS.clear()
    yield
    account_ops._DENIAL_AUDITS.clear()


@pytest.fixture()
def store(tmp_path):
    store = TokenStore(str(tmp_path / "t.db"))
    store.create_token("agent-one", account_id="acme")
    store.create_token("agent-two", account_id="beta")
    return store


class TestStore:
    def test_key_is_returned_once_and_never_again(self, store):
        created = store.create_account_key("acme", "ci", created_by="root-id")
        key = created["key"]
        assert key.startswith("act-") and len(key) == 4 + 48
        assert created["scopes"] == "token_manage" and created["created_by"] == "root-id"
        listed = store.list_account_keys("acme")
        assert [k["id"] for k in listed] == [created["id"]]
        assert key not in json.dumps(listed) and "key_hash" not in json.dumps(listed)
        assert "key" not in listed[0]

    def test_only_a_hash_is_stored(self, store):
        key = store.create_account_key("acme", created_by="x")["key"]
        with sqlite3.connect(store._db_path) as conn:
            stored = conn.execute("SELECT key_hash FROM account_keys").fetchone()[0]
        assert stored != key and key not in stored and len(stored) == 64

    def test_validation(self, store):
        key = store.create_account_key("acme", created_by="x")
        ok = store.validate_account_key(key["key"])
        assert (ok.kind, ok.account_id, ok.key_id) == ("ok", "acme", key["id"])
        assert store.list_account_keys("acme")[0]["last_used_at"] is not None
        for bad in ("", "act-" + "0" * 48, "mst-" + "0" * 48, key["key"][:-1]):
            assert store.validate_account_key(bad).kind == "invalid"

    def test_an_agent_token_is_not_a_key_and_a_key_is_not_an_agent_token(self, store):
        key = store.create_account_key("acme", created_by="x")["key"]
        assert store.validate(key) is False
        agent = store.create_token("agent-one", account_id="acme")["token"]
        assert store.validate_account_key(agent).kind == "invalid"

    def test_revoked_key_is_invalid_and_revoking_twice_changes_nothing(self, store):
        key = store.create_account_key("acme", created_by="x")
        assert store.revoke_account_key("acme", key["id"])[1] is True
        assert store.revoke_account_key("acme", key["id"])[1] is False
        assert store.validate_account_key(key["key"]).kind == "invalid"
        assert store.revoke_account_key("beta", key["id"]) is None  # another account's key
        assert store.revoke_account_key("acme", "nonexistent") is None

    def test_disabled_account_blocks_the_key_without_a_usage_trace(self, store):
        key = store.create_account_key("acme", created_by="x")
        store.set_account_state("acme", "disabled", actor="root")
        assert store.validate_account_key(key["key"]).kind == "disabled"
        assert store.list_account_keys("acme")[0]["last_used_at"] is None
        store.set_account_state("acme", "active", actor="root")
        assert store.validate_account_key(key["key"]).kind == "ok"

    def test_active_key_cap(self, store):
        keys = [store.create_account_key("acme", created_by="x") for _ in range(MAX_ACTIVE_KEYS)]
        with pytest.raises(ValueError, match="active keys"):
            store.create_account_key("acme", created_by="x")
        store.revoke_account_key("acme", keys[0]["id"])
        store.create_account_key("acme", created_by="x")  # a revoked key frees a slot
        store.create_account_key("beta", created_by="x")  # the cap is per account

    def test_the_active_key_cap_is_configurable(self, tmp_path):
        path = str(tmp_path / "capped.db")
        capped = TokenStore(path, max_account_keys=1)
        capped.create_token("agent-one", account_id="acme")
        capped.create_account_key("acme", created_by="x")
        with pytest.raises(ValueError, match="1 active keys"):
            capped.create_account_key("acme", created_by="x")
        with pytest.raises(ValueError, match="positive integer"):
            TokenStore(str(tmp_path / "zero.db"), max_account_keys=0)
        with pytest.raises(ValueError, match="positive integer"):
            TokenStore(str(tmp_path / "bool.db"), max_account_keys=True)

    def test_rotate_replaces_the_secret_and_keeps_the_key(self, store):
        created = store.create_account_key("acme", "ci", created_by="x")
        store.validate_account_key(created["key"])
        rotated, changed = store.rotate_account_key("acme", created["id"])
        assert changed is True
        assert rotated["id"] == created["id"] and rotated["label"] == "ci"
        assert rotated["key"].startswith("act-") and rotated["key"] != created["key"]
        assert rotated["last_used_at"] is None
        assert store.validate_account_key(created["key"]).kind == "invalid"
        assert store.validate_account_key(rotated["key"]).kind == "ok"
        assert "key" not in store.list_account_keys("acme")[0]

    def test_rotate_refuses_foreign_unknown_and_revoked_keys(self, store):
        created = store.create_account_key("acme", created_by="x")
        assert store.rotate_account_key("beta", created["id"]) is None
        assert store.rotate_account_key("acme", "nonexistent") is None
        store.revoke_account_key("acme", created["id"])
        revoked, changed = store.rotate_account_key("acme", created["id"])
        assert changed is False and revoked["revoked_at"] is not None
        assert store.validate_account_key(created["key"]).kind == "invalid"

    def test_create_account_and_refuse_duplicates(self, store):
        account = store.create_account("gamma", "Gamma Corp", actor="root-id")
        assert account["account_id"] == "gamma" and account["display_name"] == "Gamma Corp"
        assert account["state"] == "active" and account["updated_by"] == "root-id"
        with pytest.raises(ValueError, match="already exists"):
            store.create_account("gamma", actor="root-id")
        store.create_token("legacy-agent")
        with pytest.raises(ValueError, match="already exists"):
            store.create_account("legacy-agent", actor="root-id")  # implicit from its token
        with pytest.raises(ValueError, match="lowercase"):
            store.create_account("Bad_ID", actor="root-id")

    def test_unknown_account_and_long_label(self, store):
        with pytest.raises(ValueError, match="not found"):
            store.create_account_key("ghost-acct", created_by="x")
        with pytest.raises(ValueError, match="label"):
            store.create_account_key("acme", "x" * 121, created_by="x")

    def test_account_owns_user(self, store):
        assert store.account_owns_user("agent-one", "acme")
        assert not store.account_owns_user("agent-one", "beta")
        assert not store.account_owns_user("ghost-user", "acme")  # tokenless
        store.create_token("agent-one", account_id="beta")  # now in two accounts
        assert not store.account_owns_user("agent-one", "acme")


class TestPrincipal:
    def test_account_key_principal(self):
        principal = Principal.account_key("acme", "key12345")
        assert principal.kind is PrincipalKind.ACCOUNT_KEY and principal.account_id == "acme"
        assert principal.actor == "key12345" and not principal.is_privileged
        assert Principal.account_key("acme").actor == "account_key"

    def test_other_kinds_carry_no_key_id(self):
        with pytest.raises(ValueError):
            Principal(PrincipalKind.ADMIN, None, account_key_id="k")


def _request(url, path, token, method="GET", body=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Authorization": f"Bearer {token}"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url + path, headers=headers, method=method, data=data)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


@pytest.fixture()
def api(store):
    bus = Bus(backend=MemoryBackend())
    adapter = HttpAdapter(host="127.0.0.1", port=0, token_store=store)
    server = MansioServer(bus)
    server.add_adapter(adapter)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    time.sleep(0.3)
    host, port = adapter.address
    key = store.create_account_key("acme", "ci", created_by="root-id")
    try:
        yield f"http://{host}:{port}", store, bus, key
    finally:
        server.shutdown()
        bus.close()


def _audit(bus, msg_type=None):
    return bus.query("_system:audit", msg_type=msg_type, limit=100)


class TestTokenManage:
    def test_issue_list_revoke_within_the_account(self, api):
        url, store, bus, key = api
        status, body = _request(
            url, "/v1/account/tokens", key["key"], "POST", {"user_id": "agent-one", "label": "ci"}
        )
        assert status == 201 and body["token"]["account_id"] == "acme"
        assert body["token"]["token"].startswith("mst-")
        token_id = body["token"]["id"]
        status, listing = _request(url, "/v1/account/tokens", key["key"])
        assert status == 200 and listing["account_id"] == "acme"
        assert {t["account_id"] for t in listing["tokens"]} == {"acme"}
        assert all("token" not in t and "token_hash" not in t for t in listing["tokens"])
        status, _ = _request(url, f"/v1/account/tokens/{token_id}", key["key"], "DELETE")
        assert status == 200
        beta_id = next(t["id"] for t in store.list_tokens() if t["account_id"] == "beta")
        assert _request(url, f"/v1/account/tokens/{beta_id}", key["key"], "DELETE")[0] == 404
        assert any(t["id"] == beta_id for t in store.list_tokens())

    def test_the_minted_token_works_for_messaging_and_counts_against_the_account(self, api):
        url, store, bus, key = api
        assert store.set_account_quotas("acme", {"max_tokens": 2}) is not None
        _, body = _request(url, "/v1/account/tokens", key["key"], "POST", {"user_id": "agent-one"})
        agent = body["token"]["token"]
        status, _ = _request(
            url,
            "/v1/publish",
            agent,
            "POST",
            {
                "channel": "broadcast:agents",
                "sender": "agent-one",
                "msg_type": "chat",
                "payload": "hi",
            },
        )
        assert status == 200
        status, denied = _request(
            url, "/v1/account/tokens", key["key"], "POST", {"user_id": "agent-one"}
        )
        assert status == 403 and denied["error"] == "Quota Exceeded"

    @pytest.mark.parametrize(
        ("user_id", "reason"),
        [("agent-two", "foreign"), ("ghost-user", "tokenless"), ("agent-new", "new")],
    )
    def test_cannot_mint_for_a_foreign_or_tokenless_user(self, api, user_id, reason):
        url, store, _, key = api
        before = len(store.list_tokens())
        status, _ = _request(url, "/v1/account/tokens", key["key"], "POST", {"user_id": user_id})
        assert status == 403, reason
        assert len(store.list_tokens()) == before

    def test_a_revoked_users_id_cannot_be_claimed(self, api):
        url, store, _, key = api
        store.delete_user("agent-one")
        status, _ = _request(
            url, "/v1/account/tokens", key["key"], "POST", {"user_id": "agent-one"}
        )
        assert status == 403 and store.list_user_tokens("agent-one") == []

    def test_the_account_comes_from_the_key(self, api):
        url, store, _, key = api
        before = len(store.list_tokens())
        status, _ = _request(
            url,
            "/v1/account/tokens",
            key["key"],
            "POST",
            {"user_id": "agent-one", "account_id": "beta"},
        )
        assert status == 400
        assert len(store.list_tokens()) == before

    def test_get_account_returns_state_quotas_and_usage(self, api):
        url, store, _, key = api
        store.set_account_quotas("acme", {"max_tokens": 7})
        status, body = _request(url, "/v1/account", key["key"])
        assert status == 200
        account = body["account"]
        assert account["account_id"] == "acme" and account["state"] == "active"
        assert account["max_tokens"] == 7
        assert account["token_count"] >= 1 and account["user_count"] >= 1
        assert "key" not in json.dumps(body) and "key_hash" not in json.dumps(body)

    def test_rotate_a_token_closes_the_old_secret_and_shows_the_new_one_once(self, api):
        url, store, bus, key = api
        _, issued = _request(
            url, "/v1/account/tokens", key["key"], "POST", {"user_id": "agent-one"}
        )
        token_id, old_secret = issued["token"]["id"], issued["token"]["token"]
        status, rotated = _request(url, f"/v1/account/tokens/{token_id}/rotate", key["key"], "POST")
        assert status == 200
        new_secret = rotated["token"]["token"]
        assert rotated["token"]["id"] == token_id and new_secret != old_secret
        assert old_secret not in json.dumps(rotated)
        for secret, expected in ((old_secret, 401), (new_secret, 200)):
            status, _ = _request(
                url,
                "/v1/publish",
                secret,
                "POST",
                {
                    "channel": "broadcast:agents",
                    "sender": "agent-one",
                    "msg_type": "chat",
                    "payload": "hi",
                },
            )
            assert status == expected
        listing = _request(url, "/v1/account/tokens", key["key"])[1]
        assert all("token" not in t and "token_hash" not in t for t in listing["tokens"])
        event = next(e for e in _audit(bus) if e.msg_type == "account_token_rotated")
        payload = json.loads(event.payload)
        assert payload["actor"] == key["id"] and payload["account_id"] == "acme"
        assert event.metadata["key_id"] == key["id"]
        assert payload["detail"]["token_id"] == token_id

    def test_rotate_refuses_another_accounts_token(self, api):
        url, store, _, key = api
        beta_id = next(t["id"] for t in store.list_tokens() if t["account_id"] == "beta")
        beta_before = next(t for t in store.list_tokens() if t["id"] == beta_id)
        status, _ = _request(url, f"/v1/account/tokens/{beta_id}/rotate", key["key"], "POST")
        assert status == 404
        beta_after = next(t for t in store.list_tokens() if t["id"] == beta_id)
        assert beta_after["token_prefix"] == beta_before["token_prefix"]

    # Every authenticated route of the HTTP adapter except /v1/account/*: the list
    # follows the route table (tests/test_http_route_table.py).
    OTHER_ROUTES = [
        ("POST", "/v1/publish", {"channel": "general", "sender": "agent-one", "payload": "x"}),
        ("GET", "/v1/query?channel=general", None),
        ("GET", "/v1/channels", None),
        ("POST", "/v1/channels", {"name": "x"}),
        ("DELETE", "/v1/channels/general", None),
        ("DELETE", "/v1/messages/abc", None),
        ("POST", "/v1/admin/channels/cleanup", {}),
        ("POST", "/v1/admin/compact", {}),
        ("GET", "/v1/registry/lookup?user_id=agent-one", None),
        ("POST", "/v1/queue/claim", {"channel": "general"}),
        ("POST", "/v1/queue/ack", {"message_id": "abc"}),
        ("GET", "/v1/queue/status?message_id=abc", None),
        ("POST", "/v1/presence/heartbeat", {"user_id": "agent-one"}),
        ("GET", "/v1/presence", None),
        ("GET", "/v1/presence/agent-one", None),
        ("GET", "/v1/subscriptions?user_id=agent-one", None),
        ("POST", "/v1/subscriptions", {"stream": "general", "mode": "pull"}),
        ("GET", "/v1/channels/general/meta", None),
        ("GET", "/v1/channels/general/acl", None),
        ("PUT", "/v1/channels/general/acl", {"acl": [{"user_id": "agent-one"}]}),
        ("POST", "/v1/channels/general/acl", {"user_id": "agent-one"}),
        ("DELETE", "/v1/channels/general/acl/agent-one", None),
        ("GET", "/v1/subscribe", None),
        ("GET", "/v1/channels/general/subscribe", None),
    ]

    @pytest.mark.parametrize(("method", "path", "body"), OTHER_ROUTES)
    def test_every_other_authenticated_route_is_closed_to_a_key(self, api, method, path, body):
        url, store, bus, key = api
        assert _request(url, path, key["key"], method, body)[0] == 403
        assert bus.query("general", limit=5) == []
        assert not any(t["user_id"] is None for t in store.list_tokens())

    def test_only_the_two_public_paths_answer_a_key(self, api):
        """``/health`` and ``/v1/auth/check`` never read the principal, so they stay open."""
        url, _, _, key = api
        assert _request(url, "/health", key["key"])[0] == 200
        assert _request(url, "/v1/auth/check", key["key"])[0] == 200

    def test_supertoken_and_no_auth_are_not_account_keys(self, api):
        from mansio.operations import OperationContext, OperationError
        from mansio.operations import account_tokens as ops

        url, store, bus, _ = api
        supertoken = store.create_token(None, "root")["token"]
        assert _request(url, "/v1/account/tokens", supertoken)[0] == 403
        assert (
            _request(url, "/v1/account/tokens", supertoken, "POST", {"user_id": "agent-one"})[0]
            == 403
        )
        ctx = OperationContext(bus=bus, authz=None, token_store=store, allow_unauthenticated=True)  # type: ignore[arg-type]
        for principal in (Principal.no_auth(), Principal.supertoken(), Principal.admin()):
            with pytest.raises(OperationError) as failure:
                ops.list_tokens(ctx, principal)
            assert failure.value.kind == "forbidden"

    def test_malformed_input_and_a_supertoken_id(self, api):
        url, store, _, key = api
        for body in (
            {"user_id": "Bad Id"},
            {"user_id": 5},
            {},
            {"user_id": "agent-one", "label": 7},
        ):
            assert _request(url, "/v1/account/tokens", key["key"], "POST", body)[0] == 400
        super_id = store.create_token(None, "root")["id"]
        assert _request(url, f"/v1/account/tokens/{super_id}", key["key"], "DELETE")[0] == 404
        assert any(t["id"] == super_id for t in store.list_tokens())

    def test_key_failures(self, api):
        url, store, _, key = api
        assert _request(url, "/v1/account/tokens", "act-" + "0" * 48)[0] == 401
        store.revoke_account_key("acme", key["id"])
        assert _request(url, "/v1/account/tokens", key["key"])[0] == 401

    def test_an_agent_token_cannot_use_the_account_routes(self, api):
        url, store, _, _ = api
        agent = store.create_token("agent-one", account_id="acme")["token"]
        assert _request(url, "/v1/account/tokens", agent)[0] == 403
        assert (
            _request(url, "/v1/account/tokens", agent, "POST", {"user_id": "agent-one"})[0] == 403
        )

    def test_disabled_account_blocks_the_key_and_enabling_restores_it(self, api):
        url, store, _, key = api
        store.set_account_state("acme", "disabled", actor="root")
        status, body = _request(url, "/v1/account/tokens", key["key"])
        assert status == 403 and body["error"] == "account_disabled"
        store.set_account_state("acme", "active", actor="root")
        assert _request(url, "/v1/account/tokens", key["key"])[0] == 200

    def test_the_key_works_before_any_agent_token_exists(self, api):
        url, store, _, key = api
        for token in store.list_tokens():
            store.delete_token(token["id"])
        status, body = _request(url, "/v1/account/tokens", key["key"])
        assert status == 200 and body["tokens"] == []

    def test_audit_actor_is_the_key_and_no_secret_is_logged(self, api):
        url, store, bus, key = api
        _, issued = _request(
            url, "/v1/account/tokens", key["key"], "POST", {"user_id": "agent-one"}
        )
        _request(url, f"/v1/account/tokens/{issued['token']['id']}", key["key"], "DELETE")
        events = {e.msg_type: e for e in _audit(bus)}
        for name in ("account_token_issued", "account_token_revoked"):
            payload = json.loads(events[name].payload)
            assert payload["actor"] == key["id"] and payload["account_id"] == "acme"
            assert events[name].metadata["key_id"] == key["id"]
        everything = json.dumps(
            [e.payload for e in _audit(bus)] + [e.metadata for e in _audit(bus)]
        )
        assert key["key"] not in everything and issued["token"]["token"] not in everything


@pytest.fixture()
def admin(tmp_path):
    store = TokenStore(str(tmp_path / "t.db"))
    store.create_token("agent-one", account_id="acme")
    bus = Bus(backend=MemoryBackend())
    password = f"root-{uuid.uuid4().hex}"
    server = AdminServer(bus, port=0, auth_password=password, token_store=store)
    info = server.start()
    root = HttpClient()
    assert root.post(f"{info.url}/api/login", json={"password": password}).status_code == 200
    yield info.url, store, bus, root
    root.close()
    server.stop()
    bus.close()


class TestAdminRoutes:
    def test_create_list_revoke(self, admin):
        url, store, bus, root = admin
        created = root.post(f"{url}/api/accounts/acme/keys", json={"label": "ci"})
        assert created.status_code == 201
        key = created.json()["key"]
        assert key["key"].startswith("act-") and key["account_id"] == "acme"
        listed = root.get(f"{url}/api/accounts/acme/keys").json()["keys"]
        assert [k["id"] for k in listed] == [key["id"]] and "key" not in listed[0]
        assert key["key"] not in json.dumps(listed)
        revoked = root.delete(f"{url}/api/accounts/acme/keys/{key['id']}").json()
        assert revoked["changed"] is True and revoked["key"]["revoked_at"]
        again = root.delete(f"{url}/api/accounts/acme/keys/{key['id']}").json()
        assert again["changed"] is False and "audit_event_id" not in again
        assert store.validate_account_key(key["key"]).kind == "invalid"

    def test_audit_actor_is_the_admin_user_and_never_the_key(self, admin):
        url, store, bus, root = admin
        key = root.post(f"{url}/api/accounts/acme/keys", json={}).json()["key"]
        root.delete(f"{url}/api/accounts/acme/keys/{key['id']}")
        events = {e.msg_type: e for e in _audit(bus)}
        for name in ("account_key_created", "account_key_revoked"):
            assert json.loads(events[name].payload)["actor"] == "root"
            assert events[name].metadata["key_id"] == key["id"]
        assert key["key"] not in json.dumps([e.payload for e in _audit(bus)])

    def test_cap_unknown_account_and_bad_input(self, admin):
        url, _, _, root = admin
        for _ in range(MAX_ACTIVE_KEYS):
            assert root.post(f"{url}/api/accounts/acme/keys", json={}).status_code == 201
        assert root.post(f"{url}/api/accounts/acme/keys", json={}).status_code == 409
        assert root.post(f"{url}/api/accounts/ghost-acct/keys", json={}).status_code == 404
        assert root.get(f"{url}/api/accounts/ghost-acct/keys").status_code == 404
        assert root.post(f"{url}/api/accounts/Bad_ID/keys", json={}).status_code == 400
        assert root.post(f"{url}/api/accounts/beta/keys", json={"label": 5}).status_code == 400
        assert root.delete(f"{url}/api/accounts/acme/keys/nonexistent").status_code == 404

    def test_an_account_admin_cannot_manage_keys(self, admin):
        url, store, _, root = admin
        password = f"alice-{uuid.uuid4().hex}"
        root.post(
            f"{url}/api/accounts",
            json={"account_id": "acme", "username": "alice", "password": password},
        )
        alice = HttpClient()
        alice.post(f"{url}/api/login", json={"username": "alice", "password": password})
        assert alice.post(f"{url}/api/accounts/acme/keys", json={}).status_code == 403
        assert alice.get(f"{url}/api/accounts/acme/keys").status_code == 403
        assert store.list_account_keys("acme") == []
        alice.close()

    def test_cross_origin_changes_are_refused(self, admin):
        url, store, _, root = admin
        headers = {"Origin": "http://evil.example"}
        assert (
            root.post(f"{url}/api/accounts/acme/keys", json={}, headers=headers).status_code == 403
        )
        assert store.list_account_keys("acme") == []

    def test_create_account_returns_one_key_and_refuses_duplicates(self, admin):
        url, store, bus, root = admin
        created = root.post(
            f"{url}/api/accounts",
            json={"account_id": "gamma", "display_name": "Gamma", "label": "first"},
        )
        assert created.status_code == 201
        body = created.json()
        assert body["account"]["account_id"] == "gamma"
        assert body["account"]["display_name"] == "Gamma"
        key = body["key"]
        assert key["account_id"] == "gamma" and key["label"] == "first"
        assert key["key"].startswith("act-")
        assert store.validate_account_key(key["key"]).kind == "ok"
        listed = root.get(f"{url}/api/accounts/gamma/keys").json()["keys"]
        assert [k["id"] for k in listed] == [key["id"]]
        assert key["key"] not in json.dumps(listed)
        event = next(e for e in _audit(bus) if e.msg_type == "account_key_created")
        assert json.loads(event.payload)["account_id"] == "gamma"
        assert root.post(f"{url}/api/accounts", json={"account_id": "gamma"}).status_code == 409
        assert root.post(f"{url}/api/accounts", json={"account_id": "Bad_ID"}).status_code == 400
        assert root.post(f"{url}/api/accounts", json={"account_id": "delta"}).json()["key"]

    def test_rotate_a_key_and_refuse_revoked_or_foreign_keys(self, admin):
        url, store, bus, root = admin
        key = root.post(f"{url}/api/accounts/acme/keys", json={"label": "ci"}).json()["key"]
        rotated = root.post(f"{url}/api/accounts/acme/keys/{key['id']}/rotate")
        assert rotated.status_code == 200
        replacement = rotated.json()["key"]
        assert replacement["id"] == key["id"] and replacement["label"] == "ci"
        assert replacement["key"] != key["key"]
        assert store.validate_account_key(key["key"]).kind == "invalid"
        assert store.validate_account_key(replacement["key"]).kind == "ok"
        assert replacement["key"] not in json.dumps(
            root.get(f"{url}/api/accounts/acme/keys").json()
        )
        event = next(e for e in _audit(bus) if e.msg_type == "account_key_rotated")
        assert event.metadata["key_id"] == key["id"]
        assert (
            json.loads(event.payload)["actor"] == store.get_login_by_username("root")["account_id"]
        )
        beta_key = root.post(
            f"{url}/api/accounts", json={"account_id": "beta", "label": "beta"}
        ).json()["key"]
        assert root.post(f"{url}/api/accounts/acme/keys/{beta_key['id']}/rotate").status_code == 404
        root.delete(f"{url}/api/accounts/acme/keys/{key['id']}")
        assert root.post(f"{url}/api/accounts/acme/keys/{key['id']}/rotate").status_code == 409

    def test_an_account_admin_cannot_create_or_rotate_accounts_or_keys(self, admin):
        url, store, _, root = admin
        store.create_login("acme", "bob", "bob-password")
        key = root.post(f"{url}/api/accounts/acme/keys", json={}).json()["key"]
        bob = HttpClient()
        bob.post(f"{url}/api/login", json={"username": "bob", "password": "bob-password"})
        assert bob.post(f"{url}/api/accounts", json={"account_id": "gamma"}).status_code == 403
        assert bob.post(f"{url}/api/accounts/acme/keys/{key['id']}/rotate").status_code == 403
        assert store.validate_account_key(key["key"]).kind == "ok"
        bob.close()

    def test_delete_removes_an_account_without_agent_tokens(self, admin):
        url, store, bus, root = admin
        created = root.post(
            f"{url}/api/accounts",
            json={
                "account_id": "gamma",
                "username": "gamma-admin",
                "password": "gamma-password",
            },
        )
        assert created.status_code == 201
        key = root.post(f"{url}/api/accounts/gamma/keys", json={"label": "first"}).json()["key"]
        gamma = HttpClient()
        assert (
            gamma.post(
                f"{url}/api/login",
                json={"username": "gamma-admin", "password": "gamma-password"},
            ).status_code
            == 200
        )
        deleted = root.delete(f"{url}/api/accounts/gamma")
        assert deleted.status_code == 200
        body = deleted.json()
        assert body["deleted"] is True and body["disabled"] is False
        assert body["keys_deleted"] == 1
        assert root.get(f"{url}/api/accounts/gamma").status_code == 404
        assert store.get_account("gamma") is None
        assert store.get_login("gamma") is None
        assert store.list_account_keys("gamma") == []
        assert store.validate_account_key(key["key"]).kind == "invalid"
        assert gamma.get(f"{url}/api/me").status_code == 401
        event = next(e for e in _audit(bus) if e.msg_type == "account_deleted")
        assert event.metadata["account_id"] == "gamma"
        assert json.loads(event.payload)["detail"]["keys_deleted"] == 1
        assert root.delete(f"{url}/api/accounts/gamma").status_code == 404
        assert root.delete(f"{url}/api/accounts/root").status_code == 403
        gamma.close()

    def test_delete_with_agent_tokens_disables_instead(self, admin):
        url, store, bus, root = admin
        key = root.post(f"{url}/api/accounts/acme/keys", json={}).json()["key"]
        deleted = root.delete(f"{url}/api/accounts/acme")
        assert deleted.status_code == 200
        body = deleted.json()
        assert body["deleted"] is False and body["disabled"] is True
        assert body["tokens_affected"] == 1 and body["keys_deleted"] == 0
        account = store.get_account("acme")
        assert account["state"] == "disabled" and account["token_count"] == 1
        assert [item["id"] for item in store.list_account_keys("acme")] == [key["id"]]
        assert store.validate_account_key(key["key"]).kind == "disabled"
        event = next(e for e in _audit(bus) if e.msg_type == "account_disabled")
        assert event.metadata["account_id"] == "acme"
        assert json.loads(event.payload)["detail"]["requested"] == "delete"

    def test_delete_is_root_only_and_same_origin(self, admin):
        url, store, _, root = admin
        store.create_login("acme", "alice", "alice-password")
        alice = HttpClient()
        alice.post(f"{url}/api/login", json={"username": "alice", "password": "alice-password"})
        assert alice.delete(f"{url}/api/accounts/acme").status_code == 403
        assert store.get_account("acme") is not None
        alice.close()
        cross = root.delete(f"{url}/api/accounts/acme", headers={"Origin": "http://evil.example"})
        assert cross.status_code == 403
        assert store.get_account("acme") is not None

    def test_new_tokens_bind_an_explicit_account_and_refuse_a_move(self, admin):
        url, store, _, root = admin
        created = root.post(
            f"{url}/api/users", json={"user_id": "gamma-agent", "account_id": "gamma"}
        )
        assert created.status_code == 201
        assert created.json()["token"]["account_id"] == "gamma"

        implicit = root.post(f"{url}/api/tokens", json={"user_id": "agent-one"})
        assert implicit.status_code == 201
        assert implicit.json()["token"]["account_id"] == "acme"

        explicit = root.post(
            f"{url}/api/tokens", json={"user_id": "agent-one", "account_id": "acme"}
        )
        assert explicit.status_code == 201
        assert explicit.json()["token"]["account_id"] == "acme"

        moved = root.post(f"{url}/api/tokens", json={"user_id": "agent-one", "account_id": "beta"})
        assert moved.status_code == 403
        assert {t["account_id"] for t in store.list_user_tokens("agent-one")} == {"acme"}

        store.create_login("acme", "carol", "carol-password")
        carol = HttpClient()
        carol.post(f"{url}/api/login", json={"username": "carol", "password": "carol-password"})
        own = carol.post(f"{url}/api/tokens", json={"user_id": "agent-one", "account_id": "acme"})
        assert own.status_code == 201 and own.json()["token"]["account_id"] == "acme"
        foreign = carol.post(
            f"{url}/api/tokens", json={"user_id": "agent-one", "account_id": "beta"}
        )
        assert foreign.status_code == 403
        carol.close()
