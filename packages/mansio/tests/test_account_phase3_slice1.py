"""Account phase 3, slice 1: accounts table, disabled validation, audit, admin API."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import urllib.error
import urllib.request

import pytest
from mansio import MansioServer
from mansio._vendor.httpclient import Client as HttpClient
from mansio.adapters import HttpAdapter
from mansio.admin.server import AdminServer
from mansio.authz import ChannelAuthorizer
from mansio.backends import MemoryBackend
from mansio.bus import Bus
from mansio.operations import OperationContext, OperationError
from mansio.operations import accounts as account_ops
from mansio.principal import Principal
from mansio.token_store import TokenStore, TokenValidation
from mansio_core.contracts import ContractError
from mansio_core.contracts.admin import AccountStateRequest, parse_account_state
from mansio_core.contracts.parsers import parse_publish


@pytest.fixture()
def store(tmp_path):
    return TokenStore(str(tmp_path / "tokens.db"))


def _account(store: TokenStore, account_id: str) -> dict:
    account = store.get_account(account_id)
    assert account is not None
    return account


def _db(store: TokenStore) -> str:
    return store._db_path


def _dump(path: str, table: str) -> list[tuple]:
    with sqlite3.connect(path) as conn:
        return conn.execute(f"SELECT * FROM {table} ORDER BY 1, 2").fetchall()


class TestAccountsTable:
    def test_seed_is_idempotent_and_keeps_state(self, store):
        store.create_token("agent-alice", account_id="acme")
        store.create_token("agent-bob", account_id="acme")
        store.create_token("agent-cara")
        store.create_token(None, "super")
        first = _dump(_db(store), "accounts")
        assert [row[0] for row in first] == ["acme", "agent-cara"]
        store.set_account_state("acme", "disabled", reason="r", actor="admin")
        before = _dump(_db(store), "accounts")
        assert store.seed_accounts() == 0
        assert _dump(_db(store), "accounts") == before

    def test_reopening_the_database_is_a_no_op(self, store):
        store.create_token("agent-alice")
        before = _dump(_db(store), "accounts")
        TokenStore(_db(store))
        assert _dump(_db(store), "accounts") == before

    def test_supertoken_creates_no_account(self, store):
        store.create_token(None, "super")
        assert _dump(_db(store), "accounts") == []

    def test_old_writer_row_is_absorbed_by_reseed(self, store):
        """A token inserted without an account row is picked up by a re-seed."""
        with sqlite3.connect(_db(store)) as conn:
            conn.execute(
                "INSERT INTO tokens (id, token_hash, token_prefix, user_id, label, created_at) "
                "VALUES ('old1', 'h', 'mst-aaaa', 'agent-old', '', '2026-01-01T00:00:00+00:00')"
            )
        assert _account(store, "agent-old")["state"] == "active"  # implicit default
        assert [a["account_id"] for a in store.list_accounts()] == ["agent-old"]
        assert store.seed_accounts() == 1
        assert [row[0] for row in _dump(_db(store), "accounts")] == ["agent-old"]

    def test_create_token_upserts_account_in_the_same_transaction(self, store):
        store.create_token("agent-alice", account_id="acme")
        assert [row[0] for row in _dump(_db(store), "accounts")] == ["acme"]
        store.create_token("agent-bob", account_id="acme")
        assert len(_dump(_db(store), "accounts")) == 1

    def test_quota_columns_are_reserved_and_unset(self, store):
        store.create_token("agent-alice")
        account = store.get_account("agent-alice")
        assert account["max_tokens"] is None
        assert account["max_owned_channels"] is None
        assert account["max_publish_per_minute"] is None

    def test_no_pragma_version_bump(self, store):
        with sqlite3.connect(_db(store)) as conn:
            assert conn.execute("PRAGMA user_version").fetchone()[0] == 0


class TestAtomicity:
    def _block_accounts(self, store):
        with sqlite3.connect(_db(store)) as conn:
            conn.execute(
                "CREATE TRIGGER block_accounts BEFORE INSERT ON accounts "
                "BEGIN SELECT RAISE(ABORT, 'no accounts'); END"
            )

    def test_failed_account_upsert_leaves_no_token(self, store):
        self._block_accounts(store)
        with pytest.raises(sqlite3.Error):
            store.create_token("agent-alice")
        with sqlite3.connect(_db(store)) as conn:
            conn.execute("DROP TRIGGER block_accounts")
        store.create_token("agent-bob")  # commits on the same thread connection
        assert [t["user_id"] for t in store.list_tokens()] == ["agent-bob"]

    def test_failed_account_upsert_does_not_leak_into_a_later_commit(self, store):
        good = store.create_token("agent-bob")["token"]
        self._block_accounts(store)
        with pytest.raises(sqlite3.Error):
            store.create_token("agent-alice")
        assert store.validate(good) == "agent-bob"  # commits last_used_at
        assert [t["user_id"] for t in store.list_tokens()] == ["agent-bob"]

    def test_concurrent_disable_changes_once_and_keeps_first_reason(self, store):
        store.create_token("agent-alice", account_id="acme")
        results: list[tuple] = []
        barrier = threading.Barrier(8)

        def worker(n: int) -> None:
            barrier.wait()
            outcome = store.set_account_state("acme", "disabled", reason=f"r{n}", actor=f"a{n}")
            assert outcome is not None
            results.append(outcome)

        threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert [changed for _, changed in results].count(True) == 1
        winner = next(account for account, changed in results if changed)
        final = _account(store, "acme")
        assert final["state_reason"] == winner["state_reason"]
        assert final["state_changed_by"] == winner["state_changed_by"]


class TestDisabledValidation:
    def _tokens(self, store):
        user = store.create_token("agent-alice", account_id="acme")
        other = store.create_token("agent-bob", account_id="beta")
        sup = store.create_token(None, "super")
        return user["token"], other["token"], sup["token"]

    def test_all_validate_variants_reject_a_disabled_account(self, store):
        user, _, _ = self._tokens(store)
        store.set_account_state("acme", "disabled", reason="hold", actor="admin")
        detailed = store.validate_detailed(user)
        assert detailed.kind == "disabled"
        assert (detailed.user_id, detailed.account_id) == ("agent-alice", "acme")
        assert detailed.token_id
        assert store.validate_identity(user) is False
        assert store.validate(user) is False

    def test_valid_kinds(self, store):
        user, _, sup = self._tokens(store)
        validation = store.validate_detailed(user)
        assert validation == TokenValidation(
            "user",
            token_id=validation.token_id,
            user_id="agent-alice",
            account_id="acme",
            token_hash=validation.token_hash,
        )
        assert validation.token_hash is not None
        assert store.validate_detailed(sup).kind == "supertoken"
        assert store.validate_detailed("mst-nope").kind == "invalid"
        assert store.validate_detailed("").kind == "invalid"

    def test_last_used_at_unchanged_for_disabled_and_invalid(self, store):
        user, _, _ = self._tokens(store)
        store.set_account_state("acme", "disabled", actor="admin")
        before = _dump(_db(store), "tokens")
        store.validate_detailed(user)
        store.validate_detailed("mst-" + "0" * 48)
        assert _dump(_db(store), "tokens") == before

    def test_last_used_at_updates_for_valid_user_and_supertoken(self, store):
        user, _, sup = self._tokens(store)
        assert all(t["last_used_at"] is None for t in store.list_tokens())
        store.validate_detailed(user)
        store.validate_detailed(sup)
        used = [t["user_id"] for t in store.list_tokens() if t["last_used_at"]]
        assert sorted(used, key=str) == sorted(["agent-alice", None], key=str)

    def test_other_accounts_and_supertoken_unaffected(self, store):
        user, other, sup = self._tokens(store)
        store.set_account_state("acme", "disabled", actor="admin")
        assert store.validate(other) == "agent-bob"
        assert store.validate(sup) is None

    def test_reenable_restores_with_nothing_else_changed(self, store):
        user, _, _ = self._tokens(store)
        tokens_before = [
            {k: v for k, v in t.items() if k != "last_used_at"} for t in store.list_tokens()
        ]
        store.set_account_state("acme", "disabled", actor="admin")
        store.set_account_state("acme", "active", actor="admin")
        assert store.validate(user) == "agent-alice"
        tokens_after = [
            {k: v for k, v in t.items() if k != "last_used_at"} for t in store.list_tokens()
        ]
        assert tokens_after == tokens_before

    def test_implicit_account_can_be_disabled(self, store):
        """An account with no row (old writer) is disabled by creating its row."""
        with sqlite3.connect(_db(store)) as conn:
            conn.execute(
                "INSERT INTO tokens (id, token_hash, token_prefix, user_id, label, created_at) "
                "VALUES ('old1', 'h', 'mst-aaaa', 'agent-old', '', '2026-01-01T00:00:00+00:00')"
            )
        account, changed = store.set_account_state("agent-old", "disabled", actor="a")
        assert changed and account["state"] == "disabled"

    def test_repeat_keeps_first_reason(self, store):
        self._tokens(store)
        store.set_account_state("acme", "disabled", reason="first", actor="a")
        account, changed = store.set_account_state("acme", "disabled", reason="second", actor="b")
        assert not changed and account["state_reason"] == "first"

    def test_unknown_account(self, store):
        assert store.set_account_state("ghost-account", "disabled") is None
        assert store.get_account("ghost-account") is None


@pytest.fixture()
def world(tmp_path):
    store = TokenStore(str(tmp_path / "tokens.db"))
    bus = Bus(backend=MemoryBackend())
    store.create_token("agent-alice", account_id="acme")
    store.create_token("agent-bob", account_id="acme")
    ctx = OperationContext(
        bus=bus, authz=ChannelAuthorizer(bus), token_store=store, allow_unauthenticated=False
    )
    yield ctx, store, bus
    bus.close()


def _audit(bus):
    return bus.query("_system:audit", limit=100)


class TestOperations:
    def test_gate_admin_only(self, world):
        ctx, _, _ = world
        dto = AccountStateRequest("acme")
        for call in (
            lambda p: account_ops.account_list(ctx, p),
            lambda p: account_ops.account_get(ctx, p, "acme"),
            lambda p: account_ops.account_disable(ctx, p, dto),
            lambda p: account_ops.account_enable(ctx, p, dto),
        ):
            with pytest.raises(OperationError) as exc:
                call(Principal.user("agent-alice"))
            assert exc.value.kind == "forbidden"
            with pytest.raises(OperationError):
                call(Principal.supertoken())

    def test_unknown_and_invalid_ids(self, world):
        ctx, _, _ = world
        with pytest.raises(OperationError) as exc:
            account_ops.account_disable(ctx, Principal.admin(), AccountStateRequest("ghost-acct"))
        assert exc.value.kind == "not_found"
        with pytest.raises(OperationError) as exc:
            account_ops.account_get(ctx, Principal.admin(), "Bad ID")
        assert exc.value.kind == "bad_request"

    def test_disable_changes_state_and_writes_one_audit_event(self, world):
        ctx, store, bus = world
        report = account_ops.account_disable(
            ctx, Principal.admin(), AccountStateRequest("acme", reason="billing hold")
        )
        assert report.changed and report.previous_state == "active"
        assert report.account["state"] == "disabled"
        assert report.tokens_affected == 2
        assert report.audit_error is None
        events = _audit(bus)
        assert len(events) == 1 and events[0].id == report.audit_event_id
        event = events[0]
        assert event.msg_type == "account_disabled" and event.sender == "_system"
        payload = json.loads(event.payload)
        assert set(payload) == {"event", "account_id", "actor", "at", "detail"}
        assert payload["event"] == "account_disabled"
        assert payload["account_id"] == "acme"
        assert payload["detail"] == {"reason": "billing hold", "previous": "active"}
        assert event.metadata == {
            "audit_version": 1,
            "account_id": "acme",
            "event": "account_disabled",
        }
        assert "schema_version" not in event.metadata

    def test_audit_metadata_is_accepted_by_publish_validation(self, world):
        ctx, _, bus = world
        account_ops.account_disable(ctx, Principal.admin(), AccountStateRequest("acme"))
        event = _audit(bus)[0]
        parsed = parse_publish(
            {
                "channel": "_system:audit",
                "sender": "_system",
                "msg_type": event.msg_type,
                "payload": event.payload,
                "metadata": event.metadata,
            }
        )
        assert parsed.metadata == event.metadata

    def test_dry_run_does_not_mutate_or_audit(self, world):
        ctx, store, bus = world
        before = _dump(store._db_path, "accounts")
        report = account_ops.account_disable(
            ctx, Principal.admin(), AccountStateRequest("acme", dry_run=True)
        )
        assert report.dry_run and report.changed and report.tokens_affected == 2
        assert report.audit_event_id is None
        assert _dump(store._db_path, "accounts") == before
        assert _audit(bus) == []

    def test_disable_and_enable_are_idempotent(self, world):
        ctx, _, bus = world
        admin = Principal.admin()
        account_ops.account_disable(ctx, admin, AccountStateRequest("acme", reason="x"))
        repeat = account_ops.account_disable(ctx, admin, AccountStateRequest("acme", reason="y"))
        assert not repeat.changed and repeat.audit_event_id is None
        assert repeat.account["state_reason"] == "x"
        account_ops.account_enable(ctx, admin, AccountStateRequest("acme"))
        again = account_ops.account_enable(ctx, admin, AccountStateRequest("acme"))
        assert not again.changed
        assert [e.msg_type for e in _audit(bus)] == ["account_disabled", "account_enabled"]

    def test_audit_failure_keeps_the_change_and_reports_it(self, world, monkeypatch):
        ctx, store, bus = world

        def boom(*_a, **_k):
            raise RuntimeError("audit down")

        monkeypatch.setattr(bus, "publish", boom)
        report = account_ops.account_disable(
            ctx, Principal.admin(), AccountStateRequest("acme", reason="r")
        )
        assert report.changed and report.audit_event_id is None
        assert "audit down" in (report.audit_error or "")
        assert _account(store, "acme")["state"] == "disabled"
        assert _account(store, "acme")["state_changed_at"] is not None

    def test_lost_race_reports_unchanged_and_writes_no_second_audit(self, world, monkeypatch):
        """Another writer applies the state between this call's read and write."""
        ctx, store, bus = world
        admin = Principal.admin()
        account_ops.account_disable(ctx, admin, AccountStateRequest("acme", reason="first"))
        stale = dict(_account(store, "acme"), state="active")
        real = store.get_account
        calls = {"n": 0}

        def get_account(account_id):
            calls["n"] += 1
            return stale if calls["n"] == 1 else real(account_id)

        monkeypatch.setattr(store, "get_account", get_account)
        report = account_ops.account_disable(
            ctx, admin, AccountStateRequest("acme", reason="second")
        )
        assert report.changed is False
        assert report.previous_state == "disabled"
        assert report.audit_event_id is None
        assert report.account["state_reason"] == "first"
        assert [e.msg_type for e in _audit(bus)] == ["account_disabled"]

    def test_no_token_store(self, world):
        ctx, _, bus = world
        bare = OperationContext(
            bus=bus, authz=ChannelAuthorizer(bus), token_store=None, allow_unauthenticated=False
        )
        with pytest.raises(OperationError):
            account_ops.account_list(bare, Principal.admin())

    def test_list_and_get(self, world):
        ctx, _, _ = world
        admin = Principal.admin()
        assert [a["account_id"] for a in account_ops.account_list(ctx, admin)] == ["acme"]
        account = account_ops.account_get(ctx, admin, "acme")
        assert account["user_count"] == 2 and account["token_count"] == 2


class TestContractParser:
    def test_parse(self):
        dto = parse_account_state({"reason": "r", "dry_run": True}, "acme")
        assert dto == AccountStateRequest("acme", "r", True)
        assert parse_account_state({}, "acme") == AccountStateRequest("acme")

    @pytest.mark.parametrize("body", [{"reason": 1}, {"dry_run": "yes"}, {"reason": "x" * 501}, []])
    def test_rejects_bad_bodies(self, body):
        with pytest.raises(ContractError):
            parse_account_state(body, "acme")

    def test_rejects_bad_account_id(self):
        with pytest.raises(ContractError):
            parse_account_state({}, "Bad ID")


@pytest.fixture()
def admin_api(tmp_path):
    store = TokenStore(str(tmp_path / "tokens.db"))
    store.create_token("agent-alice", account_id="acme")
    bus = Bus(backend=MemoryBackend())
    admin = AdminServer(bus, port=0, token_store=store)
    info = admin.start()
    yield info.url, store, bus
    admin.stop()
    bus.close()


class TestAdminRoutes:
    def test_list_and_get(self, admin_api):
        url, _, _ = admin_api
        http = HttpClient()
        listing = http.get(f"{url}/api/accounts").json()
        assert [a["account_id"] for a in listing["accounts"]] == ["acme"]
        detail = http.get(f"{url}/api/accounts/acme").json()
        assert detail["account"]["state"] == "active"
        assert http.get(f"{url}/api/accounts/ghost-acct").status_code == 404
        http.close()

    def test_disable_enable_round_trip(self, admin_api):
        url, store, bus = admin_api
        token = store.list_tokens()[0]
        http = HttpClient()
        resp = http.post(f"{url}/api/accounts/acme/disable", json={"reason": "hold"})
        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] and body["changed"] and body["state"] == "disabled"
        assert body["previous_state"] == "active" and body["tokens_affected"] == 1
        assert "audit_event_id" in body and "audit_error" not in body
        again = http.post(f"{url}/api/accounts/acme/disable", json={}).json()
        assert again["changed"] is False and "audit_event_id" not in again
        enabled = http.post(f"{url}/api/accounts/acme/enable", json={}).json()
        assert enabled["changed"] and enabled["state"] == "active"
        assert token["id"]
        http.close()

    def test_dry_run_route(self, admin_api):
        url, store, _ = admin_api
        http = HttpClient()
        body = http.post(f"{url}/api/accounts/acme/disable", json={"dry_run": True}).json()
        assert body["dry_run"] and body["changed"]
        assert _account(store, "acme")["state"] == "active"
        http.close()

    def test_bad_input_and_unknown(self, admin_api):
        url, _, _ = admin_api
        http = HttpClient()
        assert (
            http.post(f"{url}/api/accounts/acme/disable", json={"dry_run": "x"}).status_code == 400
        )
        assert http.post(f"{url}/api/accounts/Bad_ID/disable", json={}).status_code == 400
        assert http.post(f"{url}/api/accounts/ghost-acct/disable", json={}).status_code == 404
        http.close()

    def test_cross_origin_is_refused(self, admin_api):
        url, store, _ = admin_api
        http = HttpClient()
        resp = http.post(
            f"{url}/api/accounts/acme/disable",
            json={},
            headers={"Origin": "http://evil.example"},
        )
        assert resp.status_code == 403
        assert _account(store, "acme")["state"] == "active"
        http.close()

    def test_missing_token_store_is_503(self):
        bus = Bus(backend=MemoryBackend())
        admin = AdminServer(bus, port=0)
        info = admin.start()
        try:
            http = HttpClient()
            for method, path in (
                ("get", "/api/accounts"),
                ("get", "/api/accounts/acme"),
                ("post", "/api/accounts/acme/disable"),
                ("post", "/api/accounts/acme/enable"),
            ):
                kwargs = {"json": {}} if method == "post" else {}
                resp = getattr(http, method)(f"{info.url}{path}", **kwargs)
                assert resp.status_code == 503, path
            http.close()
        finally:
            admin.stop()
            bus.close()

    def test_unauthenticated_session_server_is_401(self, tmp_path):
        store = TokenStore(str(tmp_path / "t.db"))
        store.create_token("agent-alice")
        bus = Bus(backend=MemoryBackend())
        admin = AdminServer(bus, port=0, token_store=store, auth_password="secret123")
        info = admin.start()
        try:
            http = HttpClient()
            assert http.get(f"{info.url}/api/accounts").status_code == 401
            assert (
                http.post(f"{info.url}/api/accounts/agent-alice/disable", json={}).status_code
                == 401
            )
            assert _account(store, "agent-alice")["state"] == "active"
            http.close()
        finally:
            admin.stop()
            bus.close()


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
def http_server(tmp_path):
    store = TokenStore(str(tmp_path / "tokens.db"))
    user = store.create_token("agent-alice", account_id="acme")["token"]
    sup = store.create_token(None, "super")["token"]
    bus = Bus(backend=MemoryBackend())
    adapter = HttpAdapter(host="127.0.0.1", port=0, token_store=store)
    server = MansioServer(bus)
    server.add_adapter(adapter)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    time.sleep(0.3)
    host, port = adapter.address
    try:
        yield f"http://{host}:{port}", store, user, sup, bus
    finally:
        server.shutdown()
        bus.close()


class TestHttpDisabled:
    def test_disabled_token_gets_403_and_no_principal(self, http_server):
        url, store, user, sup, bus = http_server
        assert _request(url, "/v1/channels", user)[0] == 200
        store.set_account_state("acme", "disabled", actor="admin")
        status, body = _request(url, "/v1/channels", user)
        assert status == 403
        assert body["error"] == "account_disabled"

    def test_disabled_token_reaches_no_operation_and_no_principal(self, http_server, monkeypatch):
        url, store, user, _, bus = http_server
        store.set_account_state("acme", "disabled", actor="admin")
        calls: list[object] = []
        monkeypatch.setattr(
            "mansio.adapters.http._principal_from_validation",
            lambda result: calls.append(result),
        )
        status, _ = _request(
            url,
            "/v1/publish",
            user,
            method="POST",
            body={"channel": "agents", "sender": "agent-alice", "payload": "hi"},
        )
        assert status == 403
        assert calls == []
        assert bus.query("agents", limit=10) == []

    def test_disabled_token_does_not_refresh_presence(self, http_server):
        url, store, user, _, bus = http_server
        store.set_account_state("acme", "disabled", actor="admin")
        assert _request(url, "/v1/channels", user)[0] == 403
        time.sleep(0.4)  # presence writes run in a background task
        assert [u.user_id for u in bus.users()] == []
        store.set_account_state("acme", "active", actor="admin")
        assert _request(url, "/v1/channels", user)[0] == 200
        time.sleep(0.4)
        assert [u.user_id for u in bus.users()] == ["agent-alice"]

    def test_unknown_token_stays_401_and_supertoken_still_works(self, http_server):
        url, store, user, sup, bus = http_server
        store.set_account_state("acme", "disabled", actor="admin")
        assert _request(url, "/v1/channels", "mst-" + "0" * 48)[0] == 401
        assert _request(url, "/v1/channels", sup)[0] == 200

    def test_reenable_restores_access(self, http_server):
        url, store, user, _, bus = http_server
        store.set_account_state("acme", "disabled", actor="admin")
        assert _request(url, "/v1/channels", user)[0] == 403
        store.set_account_state("acme", "active", actor="admin")
        assert _request(url, "/v1/channels", user)[0] == 200
