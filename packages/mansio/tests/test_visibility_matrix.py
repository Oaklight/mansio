"""Visibility matrix over HTTP: system opt-in versus the private planes.

``include_system`` (#443) and the admin toggle (#445) only widen the
``_system:*`` namespace.  These tests pin that the opt-in is *not* a bypass
for the other rules: DM, notebook, memory and private-plain-channel
visibility still decide per caller, and ``/api/channels`` stays behind the
admin session.

Extends the helpers and rules of ``test_channel_visibility.py`` (ACL deny and
allow), ``test_channel_list_privacy.py`` (default listing) and
``test_session_delivery.py`` (session isolation); none of that coverage is
repeated here.
"""

from __future__ import annotations

import http.client
import json
import urllib.parse

import pytest
from mansio.admin import AdminServer
from mansio.backends import MemoryBackend
from mansio.bus import Bus


def _req(url: str, method: str, token: str | None = None, body: dict | None = None):
    parsed = urllib.parse.urlparse(url)
    target = parsed.path + (f"?{parsed.query}" if parsed.query else "")
    conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=5)
    raw = json.dumps(body).encode() if body is not None else None
    headers: dict[str, str] = {}
    if raw is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    conn.request(method, target, body=raw, headers=headers)
    resp = conn.getresponse()
    data = json.loads(resp.read().decode() or "{}")
    status = resp.status
    conn.close()
    return status, data


def _tokens(store) -> dict[str, str]:
    return {
        user: store.create_token(user_id=user, label=f"{user} test token")["token"]
        for user in ("alice", "bob", "eve")
    }


def _names(url: str, token: str, query: str = "") -> list[str]:
    status, data = _req(f"{url}/v1/channels{query}", "GET", token)
    assert status == 200, data
    return data["channels"]


def _detail_names(url: str, token: str, query: str = "") -> list[str]:
    joiner = "&" if query else "?"
    status, data = _req(f"{url}/v1/channels{query}{joiner}detail=true", "GET", token)
    assert status == 200, data
    return [row["name"] for row in data["channels"]]


def _seed_private_planes(url: str, store, bus) -> dict[str, str]:
    """Create one channel per private plane, all owned by bob, plus system rows."""
    tok = _tokens(store)
    bus.publish("dm:bob:alice", "bob", "chat", "dm to alice")
    bus.publish("notebook:bob", "bob", "chat", "bob notes")
    bus.publish("memory:bob", "bob", "chat", "bob memory")
    status, data = _req(
        f"{url}/v1/channels",
        "POST",
        tok["bob"],
        {"name": "ops", "visibility": "private", "type": "log"},
    )
    assert status == 201, data
    bus.publish("ops", "bob", "chat", "private plain")
    bus.publish("_system:cursors:bob", "bob", "cursor_snapshot", "{}")
    bus.publish("_system:agents", "bob", "presence", "{}")
    return tok


class TestSystemOptInIsNotABypass:
    """``include_system=true`` widens only ``_system:*``; other rules still decide."""

    def test_legacy_cursor_channels_stay_closed_even_with_opt_in(self, mansio_server) -> None:
        url, store, bus, _server = mansio_server
        tok = _seed_private_planes(url, store, bus)

        assert "_system:cursors:bob" not in _names(url, tok["bob"])
        assert "_system:cursors:bob" not in _detail_names(url, tok["bob"])
        assert "_system:cursors:bob" not in _names(url, tok["bob"], "?include_system=true")
        assert "_system:cursors:bob" not in _detail_names(url, tok["bob"], "?include_system=true")
        # ``_system:agents`` is a legacy presence log, not user state: the
        # include_system opt-in does not make it readable by scoped callers.
        assert "_system:agents" not in _names(url, tok["bob"], "?include_system=true")
        assert "_system:agents" not in _detail_names(url, tok["bob"], "?include_system=true")

    @pytest.mark.parametrize("plane", ["dm:bob:alice", "notebook:bob", "memory:bob", "ops"])
    def test_opt_in_does_not_reveal_another_users_private_channel(
        self, mansio_server, plane
    ) -> None:
        url, store, bus, _server = mansio_server
        tok = _seed_private_planes(url, store, bus)

        assert plane in _names(url, tok["bob"], "?include_system=true")
        assert plane not in _names(url, tok["eve"], "?include_system=true")
        assert plane not in _detail_names(url, tok["eve"], "?include_system=true")

    def test_dm_participant_keeps_the_dm_and_nothing_else_of_bobs(self, mansio_server) -> None:
        url, store, bus, _server = mansio_server
        tok = _seed_private_planes(url, store, bus)

        listed = _names(url, tok["alice"], "?include_system=true")
        assert "dm:bob:alice" in listed
        assert not {"notebook:bob", "memory:bob", "ops"} & set(listed)

    @pytest.mark.parametrize("plane", ["dm:bob:alice", "notebook:bob", "memory:bob", "ops"])
    def test_outsider_cannot_read_or_publish_the_private_plane(self, mansio_server, plane) -> None:
        url, store, bus, _server = mansio_server
        tok = _seed_private_planes(url, store, bus)
        quoted = urllib.parse.quote(plane, safe="")

        status, data = _req(f"{url}/v1/query?channel={quoted}", "GET", tok["eve"])
        assert status == 403, data
        status, data = _req(
            f"{url}/v1/publish",
            "POST",
            tok["eve"],
            {"channel": plane, "sender": "eve", "msg_type": "chat", "payload": "x"},
        )
        assert status == 403, data

    def test_system_channels_are_scoped_to_their_owner(self, mansio_server) -> None:
        url, store, bus, _server = mansio_server
        tok = _seed_private_planes(url, store, bus)
        bus.publish("_system:cursors:alice", "alice", "cursor_snapshot", "{}")
        bus.publish("_system:notifications:alice", "bob", "notification", "for alice")

        # Legacy cursor channels and the retired presence log are closed to
        # every scoped caller, including the user named in the channel.
        for plane in ("_system:cursors:bob", "_system:cursors:alice", "_system:agents"):
            quoted = urllib.parse.quote(plane, safe="")
            for user in ("alice", "bob"):
                status, data = _req(f"{url}/v1/query?channel={quoted}", "GET", tok[user])
                assert status == 403, data

        quoted = urllib.parse.quote("_system:notifications:alice", safe="")
        status, data = _req(f"{url}/v1/query?channel={quoted}", "GET", tok["alice"])
        assert status == 200, data
        status, data = _req(f"{url}/v1/query?channel={quoted}", "GET", tok["bob"])
        assert status == 403, data

        listed = _names(url, tok["alice"], "?include_system=true")
        assert "_system:notifications:alice" in listed
        assert not {"_system:cursors:alice", "_system:cursors:bob", "_system:agents"} & set(listed)

        supertoken = store.create_token(user_id=None, label="system test")["token"]
        quoted = urllib.parse.quote("_system:agents", safe="")
        status, data = _req(f"{url}/v1/query?channel={quoted}", "GET", supertoken)
        assert status == 200, data
        assert data["count"] == 1

    @pytest.mark.parametrize("plane", ["notebook:bob", "memory:bob", "ops"])
    def test_owner_reads_and_publishes_the_private_plane(self, mansio_server, plane) -> None:
        url, store, bus, _server = mansio_server
        tok = _seed_private_planes(url, store, bus)
        quoted = urllib.parse.quote(plane, safe="")

        status, data = _req(f"{url}/v1/query?channel={quoted}", "GET", tok["bob"])
        assert status == 200, data
        assert data["count"] == 1
        status, data = _req(
            f"{url}/v1/publish",
            "POST",
            tok["bob"],
            {"channel": plane, "sender": "bob", "msg_type": "chat", "payload": "x"},
        )
        assert status == 200, data

    def test_only_the_dm_participants_read_the_dm(self, mansio_server) -> None:
        url, store, bus, _server = mansio_server
        tok = _seed_private_planes(url, store, bus)
        quoted = urllib.parse.quote("dm:bob:alice", safe="")

        for user in ("alice", "bob"):
            status, data = _req(f"{url}/v1/query?channel={quoted}", "GET", tok[user])
            assert status == 200, data
            assert data["count"] == 1
        status, data = _req(f"{url}/v1/query?channel={quoted}", "GET", tok["eve"])
        assert status == 403, data

    def test_ordinary_api_does_not_serve_the_admin_channel_view(self, mansio_server) -> None:
        url, store, bus, _server = mansio_server
        tok = _seed_private_planes(url, store, bus)

        for query in ("", "?include_system=true"):
            status, _data = _req(f"{url}/api/channels{query}", "GET", tok["bob"])
            assert status == 404


class TestAdminChannelsRequireTheAdminSession:
    """``/api/channels`` is session-gated; the opt-in changes nothing about that."""

    @pytest.fixture
    def admin(self):
        bus = Bus(backend=MemoryBackend())
        bus.publish("chat", "alice", "text", "hello")
        bus.publish("_system:agents", "alice", "presence", "{}")
        server = AdminServer(bus, port=0, auth_password="secret123")
        info = server.start()
        yield info.url
        server.stop()
        bus.close()

    @pytest.mark.parametrize("query", ["", "?include_system=true", "?include_system=false"])
    def test_anonymous_request_is_rejected(self, admin, query) -> None:
        status, _data = _req(f"{admin}/api/channels{query}", "GET")
        assert status == 401

    def test_bearer_token_is_not_an_admin_session(self, admin) -> None:
        status, _data = _req(f"{admin}/api/channels?include_system=true", "GET", "any-token")
        assert status == 401

    def test_logged_in_admin_default_hides_and_opt_in_shows(self, admin) -> None:
        parsed = urllib.parse.urlparse(admin)
        conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=5)
        conn.request(
            "POST",
            "/api/login",
            body=json.dumps({"password": "secret123"}),
            headers={"Content-Type": "application/json"},
        )
        login = conn.getresponse()
        login.read()
        cookie = login.getheader("Set-Cookie", "").split(";", 1)[0]
        assert login.status == 200
        assert cookie

        def names(query: str) -> set[str]:
            conn.request("GET", f"/api/channels{query}", headers={"Cookie": cookie})
            resp = conn.getresponse()
            data = json.loads(resp.read())
            assert resp.status == 200, data
            return {row["name"] for row in data["channels"]}

        try:
            assert names("") == {"chat"}
            assert names("?include_system=false") == {"chat"}
            assert names("?include_system=true") == {"chat", "_system:agents"}
        finally:
            conn.close()
