"""Session-directed delivery: header, subscriptions, presence, directed DMs.

The server reads an optional ``X-Mansio-Session`` header.  It is not
identity: the token still decides *who* the caller is.  A session scopes
the caller's subscription and presence rows, and a directed DM
(``dm:<sender>:<recipient>:<session>``) is readable by the recipient's
other sessions only when they carry the same session.
"""

from __future__ import annotations

import urllib.parse

from mansio._vendor.httpclient import Client as HttpClient

_NS = "session"
_GENERAL = f"project:{_NS}/general"


def _http(url: str, token: str, session: str | None = None) -> HttpClient:
    headers = {"Authorization": f"Bearer {token}"}
    if session is not None:
        headers["X-Mansio-Session"] = session
    return HttpClient(headers=headers)


def _publish(http: HttpClient, url: str, channel: str, sender: str, payload: str = "x"):
    return http.post(
        f"{url}/v1/publish",
        json={
            "channel": channel,
            "sender": sender,
            "msg_type": "chat",
            "payload": payload,
        },
    )


def _query(http: HttpClient, url: str, channel: str):
    quoted = urllib.parse.quote(channel, safe="")
    return http.get(f"{url}/v1/query?channel={quoted}&order=oldest")


def _token(store, user_id: str) -> str:
    return store.create_token(user_id=user_id, label=f"{user_id} token")["token"]


class TestSessionHeader:
    def test_invalid_charset_is_rejected(self, mansio_server) -> None:
        url, store, _bus, _server = mansio_server
        http = _http(url, _token(store, "alice"), "bad session")
        try:
            resp = http.get(f"{url}/v1/channels")
        finally:
            http.close()
        assert resp.status_code == 400
        assert "X-Mansio-Session" in resp.json()["message"]

    def test_too_long_is_rejected(self, mansio_server) -> None:
        url, store, _bus, _server = mansio_server
        http = _http(url, _token(store, "alice"), "a" * 65)
        try:
            resp = http.get(f"{url}/v1/channels")
        finally:
            http.close()
        assert resp.status_code == 400

    def test_valid_session_is_accepted(self, mansio_server) -> None:
        url, store, _bus, _server = mansio_server
        http = _http(url, _token(store, "alice"), "session_1.2-3")
        try:
            resp = http.get(f"{url}/v1/channels")
        finally:
            http.close()
        assert resp.status_code == 200

    def test_cors_preflight_advertises_the_header(self, mansio_server) -> None:
        url, _store, _bus, _server = mansio_server
        http = HttpClient()
        try:
            resp = http.request("OPTIONS", f"{url}/v1/channels")
        finally:
            http.close()
        assert resp.status_code == 204
        allowed = resp.headers.get("Access-Control-Allow-Headers") or resp.headers.get(
            "access-control-allow-headers"
        )
        assert allowed is not None
        assert "X-Mansio-Session" in allowed


def _subscribe(http: HttpClient, url: str, stream: str = _GENERAL, mode: str = "pull"):
    return http.post(f"{url}/v1/subscriptions", json={"stream": stream, "mode": mode})


def _subscriptions(http: HttpClient, url: str):
    return http.get(f"{url}/v1/subscriptions")


class TestSubscriptionSessions:
    def test_no_session_uses_the_user_level_row(self, mansio_server) -> None:
        url, store, _bus, _server = mansio_server
        http = _http(url, _token(store, "alice"))
        try:
            response = _subscribe(http, url)
            assert response.status_code == 200
            subscription = response.json()["subscription"]
            assert subscription["session_id"] == ""
        finally:
            http.close()

    def test_sessions_get_separate_subscriptions(self, mansio_server) -> None:
        url, store, _bus, _server = mansio_server
        s1 = _http(url, _token(store, "alice"), "s1")
        s2 = _http(url, _token(store, "alice"), "s2")
        no_session = _http(url, _token(store, "alice"))
        try:
            sub1 = _subscribe(s1, url).json()["subscription"]
            sub2 = _subscribe(s2, url).json()["subscription"]
            assert sub1["id"] != sub2["id"]
            assert sub1["session_id"] == "s1"
            assert sub2["session_id"] == "s2"

            assert [row["id"] for row in _subscriptions(s1, url).json()["subscriptions"]] == [
                sub1["id"]
            ]
            assert [row["id"] for row in _subscriptions(s2, url).json()["subscriptions"]] == [
                sub2["id"]
            ]
            assert {
                row["id"] for row in _subscriptions(no_session, url).json()["subscriptions"]
            } == {
                sub1["id"],
                sub2["id"],
            }
        finally:
            s1.close()
            s2.close()
            no_session.close()

    def test_another_user_cannot_advance_the_subscription(self, mansio_server) -> None:
        url, store, _bus, _server = mansio_server
        alice = _http(url, _token(store, "alice"), "s1")
        bob = _http(url, _token(store, "bob"), "s1")
        try:
            subscription = _subscribe(alice, url).json()["subscription"]
            response = bob.post(
                f"{url}/v1/subscriptions/{subscription['id']}/advance",
                json={"cursor": "msg-1"},
            )
            assert response.status_code == 404
        finally:
            alice.close()
            bob.close()


class TestLegacyCursorChannels:
    def test_no_session_writes_a_legacy_cursor_channel(self, mansio_server) -> None:
        url, store, _bus, _server = mansio_server
        token = _token(store, "alice")
        s1 = _http(url, token, "s1")
        s2 = _http(url, token, "s2")
        try:
            # Phase 4: the legacy channels are closed to scoped writers.
            for session, channel in (
                (s1, "_system:cursors:alice:s1"),
                (s2, "_system:cursors:alice:s2"),
                (s2, "_system:cursors:alice:s1"),
                (s1, "_system:cursors:alice"),
            ):
                assert _publish(session, url, channel, "alice", "{}").status_code == 403
        finally:
            s1.close()
            s2.close()

    def test_another_user_still_cannot_write_the_channel(self, mansio_server) -> None:
        url, store, _bus, _server = mansio_server
        alice = _http(url, _token(store, "alice"), "s1")
        bob = _http(url, _token(store, "bob"), "s1")
        try:
            resp = _publish(bob, url, "_system:cursors:alice:s1", "bob", "{}")
        finally:
            alice.close()
            bob.close()
        assert resp.status_code == 403


class TestPresenceSessions:
    def _heartbeat(self, http: HttpClient, url: str, user_id: str) -> int:
        return http.post(
            f"{url}/v1/presence/heartbeat",
            json={"user_id": user_id, "metadata": {"runtime": "test"}},
        ).status_code

    def test_two_sessions_produce_two_rows(self, mansio_server) -> None:
        url, store, _bus, _server = mansio_server
        token = _token(store, "alice")
        s1 = _http(url, token, "s1")
        s2 = _http(url, token, "s2")
        try:
            assert self._heartbeat(s1, url, "alice") == 200
            assert self._heartbeat(s2, url, "alice") == 200
            roster = s1.get(f"{url}/v1/presence").json()["agents"]
        finally:
            s1.close()
            s2.close()
        rows = [row for row in roster if row["user_id"] == "alice"]
        assert sorted(row["session_id"] for row in rows) == ["s1", "s2"]

    def test_lookup_selects_the_request_session(self, mansio_server) -> None:
        url, store, _bus, _server = mansio_server
        token = _token(store, "alice")
        s1 = _http(url, token, "s1")
        s2 = _http(url, token, "s2")
        try:
            assert self._heartbeat(s1, url, "alice") == 200
            assert self._heartbeat(s2, url, "alice") == 200
            one = s1.get(f"{url}/v1/presence/alice").json()
            two = s2.get(f"{url}/v1/presence/alice").json()
        finally:
            s1.close()
            s2.close()
        assert one["session_id"] == "s1"
        assert two["session_id"] == "s2"

    def test_no_session_falls_back_to_the_newest_session_row(self, mansio_server) -> None:
        url, store, _bus, _server = mansio_server
        alice_session = _http(url, _token(store, "alice"), "s1")
        # Query as bob: an alice token would refresh alice's own user-level
        # presence row on this very request and mask the fallback.
        observer = _http(url, _token(store, "bob"))
        try:
            assert self._heartbeat(alice_session, url, "alice") == 200
            body = observer.get(f"{url}/v1/presence/alice").json()
        finally:
            alice_session.close()
            observer.close()
        assert body["session_id"] == "s1"
        assert body["status"] == "online"

    def test_querying_another_agent_ignores_the_caller_session(self, mansio_server) -> None:
        url, store, _bus, _server = mansio_server
        bob_session = _http(url, _token(store, "bob"), "b1")
        alice_session = _http(url, _token(store, "alice"), "a1")
        try:
            assert self._heartbeat(bob_session, url, "bob") == 200
            resp = alice_session.get(f"{url}/v1/presence/bob")
        finally:
            bob_session.close()
            alice_session.close()
        assert resp.status_code == 200
        assert resp.json()["user_id"] == "bob"
        assert resp.json()["session_id"] == "b1"

    def test_user_level_row_keeps_the_pre_session_shape(self, mansio_server) -> None:
        url, store, _bus, _server = mansio_server
        token = _token(store, "alice")
        plain = _http(url, token)
        try:
            assert self._heartbeat(plain, url, "alice") == 200
            body = plain.get(f"{url}/v1/presence/alice").json()
        finally:
            plain.close()
        assert "session_id" not in body
        assert set(body) == {"user_id", "status", "last_seen", "metadata"}


class TestDirectedDM:
    def _setup(self, mansio_server):
        url, store, _bus, _server = mansio_server
        alice_session = _http(url, _token(store, "alice"), "a1")
        bob_b1 = _http(url, _token(store, "bob"), "b1")
        bob_b2 = _http(url, _token(store, "bob"), "b2")
        bob_plain = _http(url, _token(store, "bob"))
        return url, alice_session, bob_b1, bob_b2, bob_plain

    def test_only_the_target_session_reads_the_channel(self, mansio_server) -> None:
        url, alice, bob_b1, bob_b2, bob_plain = self._setup(mansio_server)
        try:
            assert _publish(alice, url, "dm:alice:bob:b1", "alice", "for b1").status_code == 200

            assert _query(bob_b1, url, "dm:alice:bob:b1").status_code == 200
            assert _query(bob_b2, url, "dm:alice:bob:b1").status_code == 403
            assert _query(bob_plain, url, "dm:alice:bob:b1").status_code == 403
            # The sender side reads the conversation from any session.
            assert _query(alice, url, "dm:alice:bob:b1").status_code == 200
        finally:
            for http in (alice, bob_b1, bob_b2, bob_plain):
                http.close()

    def test_other_sessions_cannot_publish_into_the_directed_channel(self, mansio_server) -> None:
        url, alice, bob_b1, bob_b2, bob_plain = self._setup(mansio_server)
        try:
            assert _publish(alice, url, "dm:alice:bob:b1", "alice").status_code == 200
            assert _publish(bob_b1, url, "dm:alice:bob:b1", "bob", "reply").status_code == 200
            assert _publish(bob_b2, url, "dm:alice:bob:b1", "bob", "reply").status_code == 403
            assert _publish(bob_plain, url, "dm:alice:bob:b1", "bob").status_code == 403
        finally:
            for http in (alice, bob_b1, bob_b2, bob_plain):
                http.close()

    def test_user_level_dm_remains_readable_by_every_session(self, mansio_server) -> None:
        url, alice, bob_b1, bob_b2, bob_plain = self._setup(mansio_server)
        try:
            assert _publish(alice, url, "dm:alice:bob", "alice", "broadcast").status_code == 200
            for http in (bob_b1, bob_b2, bob_plain):
                assert _query(http, url, "dm:alice:bob").status_code == 200
        finally:
            for http in (alice, bob_b1, bob_b2, bob_plain):
                http.close()

    def test_reply_is_visible_to_the_sender_side(self, mansio_server) -> None:
        url, alice, bob_b1, bob_b2, bob_plain = self._setup(mansio_server)
        try:
            assert _publish(alice, url, "dm:alice:bob:b1", "alice", "question").status_code == 200
            assert _publish(bob_b1, url, "dm:alice:bob:b1", "bob", "answer").status_code == 200
            body = _query(alice, url, "dm:alice:bob:b1").json()
            assert [m["payload"] for m in body["messages"]] == ["question", "answer"]
        finally:
            for http in (alice, bob_b1, bob_b2, bob_plain):
                http.close()


class TestReservedChannelLength:
    def test_directed_dm_at_the_197_char_max_publishes(self, server_url) -> None:
        first = "a" * 64
        second = "b" * 64
        session = "s" * 64
        channel = f"dm:{first}:{second}:{session}"
        assert len(channel) == 197

        http = HttpClient()
        try:
            resp = _publish(http, server_url, channel, first)
        finally:
            http.close()
        assert resp.status_code == 200

    def test_reserved_channel_over_200_chars_is_rejected(self, server_url) -> None:
        channel = "_system:" + "x" * 198
        assert len(channel) == 206

        http = HttpClient()
        try:
            resp = _publish(http, server_url, channel, "alice")
        finally:
            http.close()
        assert resp.status_code == 400


class TestDirectedDMListing:
    def _setup(self, mansio_server):
        """Two users, one directed DM, and a public channel."""
        url, store, _bus, _server = mansio_server
        token_a = _token(store, "alice")
        token_b = _token(store, "bob")
        alice = _http(url, token_a, "a1")
        alice_plain = _http(url, token_a)
        bob_b1 = _http(url, token_b, "b1")
        bob_b2 = _http(url, token_b, "b2")
        bob_plain = _http(url, token_b)
        assert (
            alice.post(
                f"{url}/v1/namespaces",
                json={"template": "project", "name": _NS, "owner": "alice"},
            ).status_code
            == 201
        )
        assert (
            alice.post(
                f"{url}/v1/namespaces/project:{_NS}/acl",
                json={"user_id": "bob", "permission": "member"},
            ).status_code
            == 200
        )
        assert (
            alice.post(
                f"{url}/v1/channels",
                json={"name": _GENERAL, "type": "log"},
            ).status_code
            == 201
        )
        assert (
            alice.post(
                f"{url}/v1/channels",
                json={"name": "dm:alice:bob:b1", "visibility": "private", "type": "log"},
            ).status_code
            == 201
        )
        assert _publish(alice, url, _GENERAL, "alice", "hello").status_code == 200
        assert _publish(alice, url, "dm:alice:bob:b1", "alice", "for b1").status_code == 200
        return (url, token_b, alice, alice_plain, bob_b1, bob_b2, bob_plain)

    def test_listing_follows_the_read_rule_for_every_session(self, mansio_server) -> None:
        url, _token_b, alice, alice_plain, bob_b1, bob_b2, bob_plain = self._setup(mansio_server)

        def listed(http: HttpClient, *, detail: bool) -> set[str]:
            suffix = "?detail=true" if detail else ""
            resp = http.get(f"{url}/v1/channels{suffix}")
            assert resp.status_code == 200
            rows = resp.json()["channels"]
            return {row["name"] if isinstance(row, dict) else row for row in rows}

        try:
            for detail in (False, True):
                # The target session sees the directed DM.
                assert "dm:alice:bob:b1" in listed(bob_b1, detail=detail)
                # The same user's other sessions and a sessionless client do not.
                assert "dm:alice:bob:b1" not in listed(bob_b2, detail=detail)
                assert "dm:alice:bob:b1" not in listed(bob_plain, detail=detail)
                # The sender side sees it from any session, with or without one.
                assert "dm:alice:bob:b1" in listed(alice, detail=detail)
                assert "dm:alice:bob:b1" in listed(alice_plain, detail=detail)
                # Other channels keep their existing visibility.
                assert _GENERAL in listed(bob_b2, detail=detail)
        finally:
            for http in (alice, alice_plain, bob_b1, bob_b2, bob_plain):
                http.close()

    def test_all_channel_poll_skips_no_directed_dm(self, mansio_server, capsys) -> None:
        """The hook's all-channel poll must not 403 on a DM for another session."""
        from mansio_client import MansioClient
        from mansio_client.agent.poll import collect

        url, token_b, alice, alice_plain, bob_b1, bob_b2, bob_plain = self._setup(mansio_server)
        for http in (alice, alice_plain, bob_b1, bob_b2, bob_plain):
            http.close()

        client = MansioClient(
            url,
            "bob",
            token=token_b,
            session_id="b2",
            derive_session_id=False,
        )
        try:
            channels, found = collect(client, None)
        finally:
            client.close()

        assert "dm:alice:bob:b1" not in channels
        assert [channel for channel, _message in found] == [_GENERAL]
        assert "skipping" not in capsys.readouterr().err
