"""Disabled-account login-denial auditing."""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request

import pytest
from mansio import MansioServer
from mansio.adapters import HttpAdapter
from mansio.authz import ChannelAuthorizer
from mansio.backends import MemoryBackend
from mansio.bus import Bus
from mansio.operations import OperationContext
from mansio.operations import accounts as account_ops
from mansio.token_store import TokenStore
from mansio_core.contracts.parsers import parse_publish

ACCOUNT = "acme"
USER = "agent-alice"


@pytest.fixture()
def store(tmp_path):
    return TokenStore(str(tmp_path / "tokens.db"))


@pytest.fixture()
def ctx(store):
    bus = Bus(backend=MemoryBackend())
    context = OperationContext(
        bus=bus,
        authz=ChannelAuthorizer(bus),
        token_store=store,
        allow_unauthenticated=False,
    )
    yield context
    bus.close()


@pytest.fixture(autouse=True)
def reset_denial_counters():
    """Keep per-process counters isolated between tests."""
    with account_ops._DENIAL_AUDIT_LOCK:
        account_ops._DENIAL_AUDITS.clear()
    yield
    account_ops.flush_denial_audits()
    with account_ops._DENIAL_AUDIT_LOCK:
        account_ops._DENIAL_AUDITS.clear()


def _login_events(bus: Bus) -> list:
    return bus.query("_system:audit", msg_type="account_login_denied", limit=1000)


def _request(url: str, token: str) -> tuple[int, dict]:
    request = urllib.request.Request(
        url + "/v1/channels",
        headers={"Authorization": f"Bearer {token}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


@pytest.fixture()
def http_server(tmp_path):
    store = TokenStore(str(tmp_path / "tokens.db"))
    entry = store.create_token(USER, label="scoped", account_id=ACCOUNT)
    bus = Bus(backend=MemoryBackend())
    adapter = HttpAdapter(host="127.0.0.1", port=0, token_store=store)
    server = MansioServer(bus)
    server.add_adapter(adapter)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    time.sleep(0.3)
    host, port = adapter.address
    try:
        yield f"http://{host}:{port}", store, entry, bus
    finally:
        server.shutdown()
        bus.close()


class TestLoginDenialCoalescing:
    def test_burst_is_one_event_with_suppressed_count(self, ctx, store):
        entry = store.create_token(USER, account_id=ACCOUNT)
        for _ in range(100):
            account_ops.audit_login_denial(ctx, ACCOUNT, entry["id"], USER)
        account_ops.flush_login_denials()

        events = _login_events(ctx.bus)
        assert len(events) == 1
        payload = json.loads(events[0].payload)
        assert payload["detail"] == {"token_id": entry["id"], "suppressed": 99}
        assert payload["actor"] is None

    def test_spread_burst_waits_for_the_last_denial(self, ctx, store, monkeypatch):
        monkeypatch.setattr(account_ops, "AUDIT_FLUSH_DELAY", 0.02)
        entry = store.create_token(USER, account_id=ACCOUNT)
        for _ in range(100):
            account_ops.audit_login_denial(ctx, ACCOUNT, entry["id"], USER)
            time.sleep(0.001)

        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not _login_events(ctx.bus):
            time.sleep(0.005)
        events = _login_events(ctx.bus)
        assert len(events) == 1
        payload = json.loads(events[0].payload)
        assert payload["detail"]["suppressed"] == 99

    def test_each_token_gets_its_own_window(self, ctx, store):
        first = store.create_token(USER, account_id=ACCOUNT)
        second = store.create_token(USER, account_id=ACCOUNT)
        for entry in (first, second):
            for _ in range(3):
                account_ops.audit_login_denial(ctx, ACCOUNT, entry["id"], USER)
        account_ops.flush_login_denials()

        events = _login_events(ctx.bus)
        assert len(events) == 2
        payloads = [json.loads(event.payload) for event in events]
        assert {payload["detail"]["token_id"] for payload in payloads} == {
            first["id"],
            second["id"],
        }
        assert {payload["detail"]["suppressed"] for payload in payloads} == {2}


class TestHttpLoginDenialAudit:
    def test_first_disabled_denial_writes_the_envelope(self, http_server):
        url, store, entry, bus = http_server
        before = store.list_tokens()
        store.set_account_state(ACCOUNT, "disabled", actor="admin")

        status, body = _request(url, entry["token"])
        assert status == 403
        assert body["error"] == "account_disabled"
        account_ops.flush_login_denials()

        events = _login_events(bus)
        assert len(events) == 1
        event = events[0]
        assert event.sender == "_system"
        payload = json.loads(event.payload)
        assert set(payload) == {"event", "account_id", "actor", "at", "detail"}
        assert payload["event"] == "account_login_denied"
        assert payload["account_id"] == ACCOUNT
        assert payload["actor"] is None
        assert payload["detail"] == {"token_id": entry["id"], "suppressed": 0}
        assert event.metadata == {
            "audit_version": 1,
            "account_id": ACCOUNT,
            "event": "account_login_denied",
            "token_id": entry["id"],
            "user_id": USER,
        }
        assert "schema_version" not in event.metadata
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

        after = store.list_tokens()
        assert after == before
        assert bus.users() == []

    def test_invalid_token_is_not_audited(self, http_server):
        url, _, _, bus = http_server
        status, _ = _request(url, "mst-not-a-token")
        assert status == 401
        account_ops.flush_login_denials()
        assert _login_events(bus) == []

    def test_enabled_account_is_not_audited(self, http_server):
        url, _, entry, bus = http_server
        status, _ = _request(url, entry["token"])
        assert status == 200
        account_ops.flush_login_denials()
        assert _login_events(bus) == []
