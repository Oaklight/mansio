"""``GET``/``PUT`` ``/v1/cursors``: HTTP round trip over every backend kind.

Memory and SQLite have a ``CursorStore`` table; Maildir does not, so its
cursors live only in the legacy ``_system:cursors:*`` snapshot channel.  The
endpoint must behave the same on all three.
"""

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
from mansio.backends.maildir import MaildirBackend
from mansio.bus import Bus
from mansio.operations.cursors import import_legacy_cursors
from mansio.token_store import TokenStore

A1, A2, A3 = "01a2-0001", "01a2-0002", "01a2-0003"


@pytest.fixture(params=["memory", "sqlite", "maildir"])
def cursor_server(request, tmp_path):
    """Yield ``(url, tokens, bus)`` for a token-auth server on one backend kind."""
    if request.param == "memory":
        backend = MemoryBackend()
    elif request.param == "sqlite":
        backend = SQLiteBackend(str(tmp_path / "cursors.db"))
    else:
        backend = MaildirBackend(str(tmp_path / "maildir"))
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


def _put(url, token, cursors, session=None, **extra):
    return _call(url, "PUT", "/v1/cursors", token, {"cursors": cursors, **extra}, session)


def _get(url, token, session=None, query=""):
    return _call(url, "GET", f"/v1/cursors{query}", token, None, session)


def _legacy_snapshot(bus, channel):
    msgs = bus.query(channel, limit=1, order="newest")
    return json.loads(msgs[0].payload) if msgs else None


def _old_client_save(bus, channel, cursors):
    """What a client without the endpoint does: read the snapshot, merge, publish."""
    stored = _legacy_snapshot(bus, channel) or {}
    for name, cursor in cursors.items():
        if cursor > stored.get(name, ""):
            stored[name] = cursor
    bus.publish(channel, "alice", "cursor_snapshot", json.dumps(stored))


class TestRoundTrip:
    def test_empty_read(self, cursor_server) -> None:
        url, tok, _bus = cursor_server
        assert _get(url, tok["alice"]) == (200, {"cursors": {}})

    def test_put_returns_the_merged_map_and_get_matches(self, cursor_server) -> None:
        url, tok, _bus = cursor_server
        status, data = _put(url, tok["alice"], {"general": A1, "dev": A2}, session="s1")
        assert (status, data) == (200, {"cursors": {"general": A1, "dev": A2}})
        assert _get(url, tok["alice"], session="s1") == (200, {"cursors": data["cursors"]})

    def test_larger_id_wins_per_channel(self, cursor_server) -> None:
        url, tok, _bus = cursor_server
        _put(url, tok["alice"], {"general": A3, "dev": A1}, session="s1")
        status, data = _put(url, tok["alice"], {"general": A1, "dev": A2, "ops": A1}, session="s1")
        assert status == 200
        assert data["cursors"] == {"general": A3, "dev": A2, "ops": A1}

    def test_empty_put_returns_the_stored_map(self, cursor_server) -> None:
        url, tok, _bus = cursor_server
        _put(url, tok["alice"], {"general": A2}, session="s1")
        assert _put(url, tok["alice"], {}, session="s1") == (200, {"cursors": {"general": A2}})


class TestIsolation:
    def test_sessions_are_independent(self, cursor_server) -> None:
        url, tok, _bus = cursor_server
        _put(url, tok["alice"], {"general": A1}, session="s1")
        _put(url, tok["alice"], {"general": A3}, session="s2")
        assert _get(url, tok["alice"], session="s1")[1]["cursors"] == {"general": A1}
        assert _get(url, tok["alice"], session="s2")[1]["cursors"] == {"general": A3}

    def test_session_read_is_filled_from_the_user_level_map(self, cursor_server) -> None:
        url, tok, _bus = cursor_server
        _put(url, tok["alice"], {"general": A2, "dev": A1})
        _put(url, tok["alice"], {"general": A3}, session="s1")
        status, data = _get(url, tok["alice"], session="s1")
        # The session map wins where it has a channel; the user-level map fills the rest.
        assert (status, data["cursors"]) == (200, {"general": A3, "dev": A1})
        assert _get(url, tok["alice"])[1]["cursors"] == {"general": A2, "dev": A1}

    def test_users_are_independent(self, cursor_server) -> None:
        url, tok, _bus = cursor_server
        _put(url, tok["alice"], {"general": A3}, session="s1")
        assert _get(url, tok["bob"], session="s1")[1]["cursors"] == {}


class TestLegacyCoexistence:
    def test_legacy_snapshot_is_read(self, cursor_server) -> None:
        url, tok, bus = cursor_server
        bus.publish(
            "_system:cursors:alice:s1", "alice", "cursor_snapshot", json.dumps({"general": A2})
        )
        # Phase 3: a table backend reads only the table until the snapshot is
        # imported; a backend without one keeps the legacy channel as its store.
        expected = {} if bus.cursors_supported else {"general": A2}
        assert _get(url, tok["alice"], session="s1")[1]["cursors"] == expected
        import_legacy_cursors(bus)
        assert _get(url, tok["alice"], session="s1")[1]["cursors"] == {"general": A2}

    def test_import_merges_per_channel_and_later_legacy_writes_are_ignored(
        self, cursor_server
    ) -> None:
        url, tok, bus = cursor_server
        _put(url, tok["alice"], {"general": A1, "dev": A3}, session="s1")
        _old_client_save(
            bus, "_system:cursors:alice:s1", {"general": A3, "dev": A1, "legacy-only": A2}
        )
        if not bus.cursors_supported:
            # No table: the legacy snapshot is the store, written by both sides.
            data = _get(url, tok["alice"], session="s1")[1]["cursors"]
            assert data == {"general": A3, "dev": A3, "legacy-only": A2}
            return
        import_legacy_cursors(bus)
        status, data = _get(url, tok["alice"], session="s1")
        assert (status, data["cursors"]) == (
            200,
            {"general": A3, "dev": A3, "legacy-only": A2},
        )
        # Once imported, a further old-client advance no longer shows up.
        _old_client_save(bus, "_system:cursors:alice:s1", {"general": A3, "later": A3})
        assert "later" not in _get(url, tok["alice"], session="s1")[1]["cursors"]

    def test_put_publishes_the_post_merge_map_only_without_a_table(self, cursor_server) -> None:
        url, tok, bus = cursor_server
        bus.publish("_system:cursors:alice:s1", "alice", "cursor_snapshot", json.dumps({"old": A1}))
        _status, data = _put(url, tok["alice"], {"general": A2}, session="s1")
        assert data["cursors"] == (
            {"general": A2} if bus.cursors_supported else {"old": A1, "general": A2}
        )
        # With a table the legacy snapshot is left alone by default (and not
        # read); without one it is the only store.
        expected = {"old": A1} if bus.cursors_supported else {"old": A1, "general": A2}
        assert _legacy_snapshot(bus, "_system:cursors:alice:s1") == expected

    def test_unreadable_legacy_snapshot_is_ignored(self, cursor_server) -> None:
        url, tok, bus = cursor_server
        bus.publish("_system:cursors:alice", "alice", "cursor_snapshot", "not json")
        assert _get(url, tok["alice"])[1]["cursors"] == {}
        assert _put(url, tok["alice"], {"general": A1})[1]["cursors"] == {"general": A1}


class TestAuthorization:
    def test_scoped_user_cannot_name_another_user(self, cursor_server) -> None:
        url, tok, _bus = cursor_server
        assert _get(url, tok["alice"], query="?user_id=bob")[0] == 403
        assert _put(url, tok["alice"], {"general": A1}, user_id="bob")[0] == 403

    def test_scoped_user_may_name_itself(self, cursor_server) -> None:
        url, tok, _bus = cursor_server
        assert _put(url, tok["alice"], {"general": A1}, user_id="alice")[0] == 200
        assert _get(url, tok["alice"], query="?user_id=alice")[1]["cursors"] == {"general": A1}

    def test_privileged_caller_must_name_a_user(self, cursor_server) -> None:
        url, tok, _bus = cursor_server
        assert _get(url, tok["admin"])[0] == 400
        assert _put(url, tok["admin"], {"general": A1})[0] == 400
        assert _get(url, tok["admin"], query="?user_id=Bad%20Name")[0] == 400

    def test_privileged_caller_reads_and_writes_for_a_user(self, cursor_server) -> None:
        url, tok, _bus = cursor_server
        assert _put(url, tok["admin"], {"general": A2}, user_id="bob", session=None)[0] == 200
        assert _get(url, tok["bob"])[1]["cursors"] == {"general": A2}
        assert _get(url, tok["admin"], query="?user_id=bob")[1]["cursors"] == {"general": A2}

    def test_unauthenticated_request_is_rejected(self, cursor_server) -> None:
        url, _tok, _bus = cursor_server
        assert _get(url, None)[0] == 401
        assert _put(url, None, {"general": A1})[0] == 401


class TestValidation:
    @pytest.mark.parametrize(
        "body",
        [
            {},
            {"cursors": []},
            {"cursors": {"general": 1}},
            {"cursors": {"general": ""}},
            {"cursors": {"general": "has space"}},
            {"cursors": {"general": "x" * 129}},
            {"cursors": {"": A1}},
            {"cursors": {"bad\nname": A1}},
            {"cursors": {"general": A1}, "user_id": 7},
        ],
    )
    def test_malformed_body_is_a_400_and_writes_nothing(self, cursor_server, body) -> None:
        url, tok, bus = cursor_server
        assert _call(url, "PUT", "/v1/cursors", tok["alice"], body)[0] == 400
        assert _get(url, tok["alice"])[1]["cursors"] == {}
        assert _legacy_snapshot(bus, "_system:cursors:alice") is None

    def test_non_object_body_is_a_400(self, cursor_server) -> None:
        url, tok, _bus = cursor_server
        assert _call(url, "PUT", "/v1/cursors", tok["alice"], ["general"])[0] == 400

    def test_too_many_channels_is_a_400(self, cursor_server) -> None:
        url, tok, _bus = cursor_server
        cursors = {f"c{n}": A1 for n in range(1001)}
        assert _put(url, tok["alice"], cursors)[0] == 400


class TestClientAdoption:
    """A real ``MansioClient`` persisting through the endpoint, per backend kind."""

    def _client(self, url, tokens, session="s1"):
        from mansio_client import MansioClient

        return MansioClient(url, "alice", token=tokens["alice"], session_id=session)

    def test_poll_persists_through_the_endpoint_and_a_restart_resumes(self, cursor_server) -> None:
        url, tok, bus = cursor_server
        first_id = bus.publish("general", "bob", "chat", "one")
        second_id = bus.publish("general", "bob", "chat", "two")

        client = self._client(url, tok)
        try:
            assert [m.payload for m in client.channel_poll("general")] == ["one", "two"]
            assert client._cursor_endpoint is True
        finally:
            client.close()

        assert _get(url, tok["alice"], session="s1")[1]["cursors"] == {"general": second_id}
        if bus.cursors_supported:
            assert bus.get_cursors("alice", "s1") == {"general": second_id}
        # Only a backend without a table keeps the legacy snapshot current.
        legacy = _legacy_snapshot(bus, "_system:cursors:alice:s1")
        assert legacy == (None if bus.cursors_supported else {"general": second_id})

        resumed = self._client(url, tok)
        try:
            assert resumed.channel_poll("general") == []
            bus.publish("general", "bob", "chat", "three")
            assert [m.payload for m in resumed.channel_poll("general")] == ["three"]
        finally:
            resumed.close()
        assert first_id < second_id

    def test_a_session_resumes_from_the_user_level_position(self, cursor_server) -> None:
        url, tok, bus = cursor_server
        bus.publish("general", "bob", "chat", "one")
        user_level = self._client(url, tok, session=None)
        try:
            user_level.channel_poll("general")
        finally:
            user_level.close()

        bus.publish("general", "bob", "chat", "two")
        session_client = self._client(url, tok, session="s9")
        try:
            assert [m.payload for m in session_client.channel_poll("general")] == ["two"]
        finally:
            session_client.close()
