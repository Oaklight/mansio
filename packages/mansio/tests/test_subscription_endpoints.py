"""Subscription HTTP endpoints over Memory and SQLite backends."""

from __future__ import annotations

import http.client
import json
import threading
import time
import urllib.parse

import pytest
from mansio import MansioServer
from mansio.adapters.http import HttpAdapter
from mansio.backends import MemoryBackend, SQLiteBackend
from mansio.bus import Bus
from mansio.token_store import TokenStore
from mansio_core.types import ChannelMeta

A1, A2 = "01a2-0001", "01a2-0002"


@pytest.fixture(params=("memory", "sqlite"))
def subscription_server(request, tmp_path):
    backend = (
        MemoryBackend()
        if request.param == "memory"
        else SQLiteBackend(str(tmp_path / "subscriptions.db"))
    )
    store = TokenStore(str(tmp_path / "tokens.db"))
    bus = Bus(backend=backend)
    adapter = HttpAdapter(host="127.0.0.1", port=0, token_store=store)
    server = MansioServer(bus)
    server.add_adapter(adapter)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    time.sleep(0.3)
    host, port = adapter.address
    tokens = {
        user: store.create_token(user_id=user, label=user)["token"] for user in ("alice", "bob")
    }
    tokens["admin"] = store.create_token(user_id=None, label="admin")["token"]
    yield f"http://{host}:{port}", tokens, bus
    server.shutdown()
    bus.close()


def _call(url, method, path, token=None, body=None, session=None):
    parsed = urllib.parse.urlparse(url)
    conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=5)
    headers = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if session:
        headers["X-Mansio-Session"] = session
    raw = None
    if body is not None:
        raw = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    conn.request(method, path, body=raw, headers=headers)
    resp = conn.getresponse()
    data = json.loads(resp.read().decode() or "{}")
    conn.close()
    return resp.status, data


def _create(url, token, stream="general", mode="pull", filter=None, session=None, user_id=None):
    body = {"stream": stream, "mode": mode, "filter": filter}
    if user_id is not None:
        body["user_id"] = user_id
    return _call(url, "POST", "/v1/subscriptions", token, body, session)


def _list(url, token, session=None, query=""):
    return _call(url, "GET", f"/v1/subscriptions{query}", token, None, session)


def _advance(url, token, sub_id, cursor, session=None):
    return _call(
        url, "POST", f"/v1/subscriptions/{sub_id}/advance", token, {"cursor": cursor}, session
    )


def _delete(url, token, sub_id, session=None):
    return _call(url, "DELETE", f"/v1/subscriptions/{sub_id}", token, None, session)


class TestRoundTrip:
    def test_empty_list(self, subscription_server) -> None:
        url, tok, _bus = subscription_server
        assert _list(url, tok["alice"]) == (200, {"subscriptions": []})

    def test_create_returns_the_subscription(self, subscription_server) -> None:
        url, tok, _bus = subscription_server
        status, data = _create(url, tok["alice"], filter={"msg_type": "chat"}, session="s1")
        assert status == 200
        sub = data["subscription"]
        assert sub["user_id"] == "alice"
        assert sub["session_id"] == "s1"
        assert sub["stream"] == "general"
        assert sub["mode"] == "pull"
        assert sub["filter"] == {"msg_type": "chat"}
        assert sub["cursor"] == ""

    def test_create_is_idempotent(self, subscription_server) -> None:
        url, tok, _bus = subscription_server
        _status, first = _create(url, tok["alice"], session="s1")
        _status, again = _create(url, tok["alice"], session="s1")
        assert first["subscription"]["id"] == again["subscription"]["id"]

    def test_advance_and_list(self, subscription_server) -> None:
        url, tok, _bus = subscription_server
        _status, created = _create(url, tok["alice"], session="s1")
        sub_id = created["subscription"]["id"]

        status, moved = _advance(url, tok["alice"], sub_id, A2, session="s1")
        assert status == 200
        assert moved["subscription"]["cursor"] == A2

        _status, back = _advance(url, tok["alice"], sub_id, A1, session="s1")
        assert back["subscription"]["cursor"] == A2

        status, listed = _list(url, tok["alice"], session="s1")
        assert status == 200
        assert [s["id"] for s in listed["subscriptions"]] == [sub_id]

    def test_delete(self, subscription_server) -> None:
        url, tok, _bus = subscription_server
        _status, created = _create(url, tok["alice"], session="s1")
        sub_id = created["subscription"]["id"]

        assert _delete(url, tok["alice"], sub_id, session="s1") == (
            200,
            {"deleted": True, "id": sub_id},
        )
        assert _list(url, tok["alice"], session="s1") == (200, {"subscriptions": []})
        assert _delete(url, tok["alice"], sub_id, session="s1")[0] == 404


class TestIsolationAndAuthz:
    def test_sessions_are_independent(self, subscription_server) -> None:
        url, tok, _bus = subscription_server
        _create(url, tok["alice"], stream="general", session="s1")
        _create(url, tok["alice"], stream="dev", session="s2")
        _status, listed = _list(url, tok["alice"], session="s1")
        assert [s["stream"] for s in listed["subscriptions"]] == ["general"]

    def test_another_user_cannot_advance_or_delete(self, subscription_server) -> None:
        url, tok, _bus = subscription_server
        _status, created = _create(url, tok["alice"], session="s1")
        sub_id = created["subscription"]["id"]
        assert _advance(url, tok["bob"], sub_id, A1)[0] == 404
        assert _delete(url, tok["bob"], sub_id)[0] == 404

    def test_a_privileged_caller_names_the_owner(self, subscription_server) -> None:
        url, tok, _bus = subscription_server
        _create(url, tok["alice"], session="s1")
        status, listed = _list(url, tok["admin"], query="?user_id=alice")
        assert status == 200
        assert [s["stream"] for s in listed["subscriptions"]] == ["general"]

    def test_record_stream_is_owner_only(self, subscription_server) -> None:
        url, tok, bus = subscription_server
        bus.create_channel(
            ChannelMeta(
                name="notes",
                owner="alice",
                visibility="public",
                created_at="2026-01-01T00:00:00+00:00",
                type="record",
            )
        )
        assert _create(url, tok["alice"], stream="notes")[0] == 200
        assert _create(url, tok["bob"], stream="notes")[0] == 403


class TestOldRouteGone:
    @pytest.mark.parametrize("method", ["GET", "PUT"])
    def test_cursors_route_is_gone(self, subscription_server, method) -> None:
        url, tok, _bus = subscription_server
        status, _data = _call(url, method, "/v1/cursors", tok["alice"])
        assert status == 404
