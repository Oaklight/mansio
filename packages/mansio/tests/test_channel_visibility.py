"""Private policy-stream visibility and ACLs over HTTP (issue #356).

A namespaced stream is private by default: the namespace owner and explicit
ACL entries decide access.  ``ChannelAuthorizer`` falls back to the
namespace ACL after the channel ACL denies, so a namespace grant reaches
every stream that has no wider channel grant.
"""

from __future__ import annotations

import http.client
import json
import urllib.parse

import pytest
from conftest import http_create_namespace
from mansio.authz import ChannelAuthorizer
from mansio.backends import MemoryBackend
from mansio.bus import Bus

NAMESPACE = "team"
PROJECT_NAMESPACE = "project:team"
PRIVATE = f"{PROJECT_NAMESPACE}/ops"
QUEUE = f"{PROJECT_NAMESPACE}/tasks"
PUBLIC = "broadcast:news"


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
        for user in ("alice", "bob", "carol", "eve")
    }


def _project(url: str, token: str, name: str = NAMESPACE) -> None:
    status, data = http_create_namespace(url, token, template="project", name=name)
    assert status == 201, data


def _create(url: str, token: str, name: str, visibility: str, stream_type: str = "log") -> None:
    status, data = _req(
        f"{url}/v1/channels",
        "POST",
        token,
        {"name": name, "visibility": visibility, "type": stream_type},
    )
    assert status == 201, data


def _publish(url: str, token: str, sender: str, channel: str) -> int:
    status, _data = _req(
        f"{url}/v1/publish",
        "POST",
        token,
        {"channel": channel, "sender": sender, "msg_type": "chat", "payload": "hi"},
    )
    return status


def _add_acl(url: str, token: str, channel: str, user: str, permission: str) -> None:
    status, data = _req(
        f"{url}/v1/channels/{channel}/acl",
        "POST",
        token,
        {"user_id": user, "permission": permission},
    )
    assert status == 201, data


def _channels(url: str, token: str, detail: bool = False) -> list:
    suffix = "?detail=true" if detail else ""
    status, data = _req(f"{url}/v1/channels{suffix}", "GET", token)
    assert status == 200, data
    return data["channels"]


class TestPrivatePolicyStream:
    def test_owner_has_full_access(self, mansio_server) -> None:
        url, store, _bus, _server = mansio_server
        tok = _tokens(store)
        _project(url, tok["alice"])
        _create(url, tok["alice"], PRIVATE, "private")

        assert _publish(url, tok["alice"], "alice", PRIVATE) == 200

        status, data = _req(f"{url}/v1/query?channel={PRIVATE}", "GET", tok["alice"])
        assert status == 200, data
        assert data["count"] == 1

        status, _data = _req(f"{url}/v1/channels/{PRIVATE}/meta", "GET", tok["alice"])
        assert status == 200
        assert PRIVATE in _channels(url, tok["alice"])
        assert any(ch["name"] == PRIVATE for ch in _channels(url, tok["alice"], detail=True))

    def test_stranger_is_denied_everywhere(self, mansio_server) -> None:
        url, store, _bus, _server = mansio_server
        tok = _tokens(store)
        _project(url, tok["alice"])
        _create(url, tok["alice"], PRIVATE, "private")
        assert _publish(url, tok["alice"], "alice", PRIVATE) == 200

        assert _publish(url, tok["eve"], "eve", PRIVATE) == 403

        status, data = _req(f"{url}/v1/query?channel={PRIVATE}", "GET", tok["eve"])
        assert status == 403, data

        status, _data = _req(f"{url}/v1/channels/{PRIVATE}/meta", "GET", tok["eve"])
        assert status == 404

        assert PRIVATE not in _channels(url, tok["eve"])
        assert not any(ch["name"] == PRIVATE for ch in _channels(url, tok["eve"], detail=True))

    def test_acl_viewer_reads_but_cannot_publish(self, mansio_server) -> None:
        url, store, _bus, _server = mansio_server
        tok = _tokens(store)
        _project(url, tok["alice"])
        _create(url, tok["alice"], PRIVATE, "private")
        assert _publish(url, tok["alice"], "alice", PRIVATE) == 200
        _add_acl(url, tok["alice"], PRIVATE, "bob", "viewer")

        status, data = _req(f"{url}/v1/query?channel={PRIVATE}", "GET", tok["bob"])
        assert status == 200, data
        assert data["count"] == 1

        assert _publish(url, tok["bob"], "bob", PRIVATE) == 403

        status, _data = _req(f"{url}/v1/channels/{PRIVATE}/meta", "GET", tok["bob"])
        assert status == 200
        assert PRIVATE in _channels(url, tok["bob"])

    def test_acl_member_can_publish(self, mansio_server) -> None:
        url, store, _bus, _server = mansio_server
        tok = _tokens(store)
        _project(url, tok["alice"])
        _create(url, tok["alice"], PRIVATE, "private")
        _add_acl(url, tok["alice"], PRIVATE, "carol", "member")

        assert _publish(url, tok["carol"], "carol", PRIVATE) == 200

    def test_queue_claim_uses_the_same_rule(self, mansio_server) -> None:
        url, store, _bus, _server = mansio_server
        tok = _tokens(store)
        _project(url, tok["alice"])
        status, _data = _req(
            f"{url}/v1/publish",
            "POST",
            tok["alice"],
            {
                "channel": QUEUE,
                "sender": "alice",
                "msg_type": "task",
                "payload": "private task",
                "queue": True,
            },
        )
        assert status == 200

        status, data = _req(f"{url}/v1/queue/claim", "POST", tok["eve"], {"channel": QUEUE})
        assert status == 403, data
        assert "cannot publish" in data["message"]

    def test_claim_by_id_cannot_reach_a_private_message_from_another_channel(
        self, mansio_server
    ) -> None:
        url, store, _bus, _server = mansio_server
        tok = _tokens(store)
        _project(url, tok["alice"])
        _project(url, tok["eve"], name="eve-team")
        _create(url, tok["eve"], "project:eve-team/jobs", "private", stream_type="queue")
        status, data = _req(
            f"{url}/v1/publish",
            "POST",
            tok["alice"],
            {
                "channel": QUEUE,
                "sender": "alice",
                "msg_type": "task",
                "payload": "private task",
                "queue": True,
            },
        )
        assert status == 200
        private_id = data["message_id"]

        # Eve names the private message while claiming on a channel she may use.
        status, data = _req(
            f"{url}/v1/queue/claim",
            "POST",
            tok["eve"],
            {"channel": "project:eve-team/jobs", "message_id": private_id},
        )
        assert (status, data) == (200, {"claimed": False})

        # Naming the private channel itself is still refused outright.
        status, _data = _req(
            f"{url}/v1/queue/claim",
            "POST",
            tok["eve"],
            {"channel": QUEUE, "message_id": private_id},
        )
        assert status == 403

        # And the message is still unclaimed for its owner.
        status, data = _req(f"{url}/v1/queue/claim", "POST", tok["alice"], {"channel": QUEUE})
        assert status == 200
        assert data["result"]["message"]["id"] == private_id


class TestPublicStructuralChannel:
    def test_unchanged_for_any_token(self, mansio_server) -> None:
        url, store, _bus, _server = mansio_server
        tok = _tokens(store)
        assert _publish(url, tok["alice"], "alice", PUBLIC) == 200

        # A broadcast topic is public to read, but only its first publisher
        # may write.
        assert _publish(url, tok["eve"], "eve", PUBLIC) == 403
        status, data = _req(f"{url}/v1/query?channel={PUBLIC}", "GET", tok["eve"])
        assert status == 200, data
        status, _data = _req(f"{url}/v1/channels/{PUBLIC}/meta", "GET", tok["eve"])
        assert status == 200
        assert PUBLIC in _channels(url, tok["eve"])


class TestSuperTokenAndNoAuth:
    def test_supertoken_reads_private_policy_stream(self, mansio_server) -> None:
        url, store, _bus, _server = mansio_server
        tok = _tokens(store)
        _project(url, tok["alice"])
        _create(url, tok["alice"], PRIVATE, "private")
        assert _publish(url, tok["alice"], "alice", PRIVATE) == 200
        supertoken = store.create_token(user_id=None, label="super")["token"]

        status, data = _req(f"{url}/v1/query?channel={PRIVATE}", "GET", supertoken)
        assert status == 200, data

    def test_no_auth_reads_private_policy_stream(self, server_url) -> None:
        status, data = http_create_namespace(
            server_url, None, template="project", name=NAMESPACE, owner="alice"
        )
        assert status == 201, data
        status, data = _req(
            f"{server_url}/v1/channels",
            "POST",
            None,
            {"name": PRIVATE, "owner": "alice", "visibility": "private", "type": "log"},
        )
        assert status == 201, data
        status, _data = _req(
            f"{server_url}/v1/publish",
            "POST",
            None,
            {"channel": PRIVATE, "sender": "alice", "msg_type": "chat", "payload": "hi"},
        )
        assert status == 200

        status, data = _req(f"{server_url}/v1/query?channel={PRIVATE}", "GET")
        assert status == 200, data


class TestAuthorizerStoreDelegation:
    def test_store_decides_policy_streams(self) -> None:
        bus = Bus(MemoryBackend())
        try:
            from conftest import create_project_namespace

            create_project_namespace(bus, NAMESPACE, "alice")
            bus.create_channel(PRIVATE, "alice", visibility="private", namespace=PROJECT_NAMESPACE)
            from mansio_core.types import ACLEntry

            bus.add_acl_entry(ACLEntry(channel=PRIVATE, user_id="reader", permission="viewer"))
            bus.add_acl_entry(ACLEntry(channel=PRIVATE, user_id="writer", permission="member"))
            authz = ChannelAuthorizer(bus)

            assert authz.can_read("alice", PRIVATE)
            assert authz.can_publish("alice", PRIVATE)
            assert authz.can_read("reader", PRIVATE)
            assert not authz.can_publish("reader", PRIVATE)
            assert authz.can_publish("writer", PRIVATE)
            assert not authz.can_read("eve", PRIVATE)
            assert not authz.can_publish("eve", PRIVATE)
            denial = authz.publish_denial("eve", PRIVATE)
            assert denial is not None
            assert "cannot publish" in denial
        finally:
            bus.close()

    def test_unregistered_channel_stays_public(self) -> None:
        bus = Bus(MemoryBackend())
        try:
            authz = ChannelAuthorizer(bus)
            assert authz.can_read("eve", "general")
            assert authz.can_publish("eve", "general")
        finally:
            bus.close()

    def test_backend_without_channel_store_stays_open(self, tmp_path) -> None:
        from mansio.backends.maildir import MaildirBackend

        bus = Bus(MaildirBackend(tmp_path / "mail"))
        try:
            authz = ChannelAuthorizer(bus)
            assert authz.can_read("eve", "general")
            assert authz.can_publish("eve", "general")
            # A private row cannot be created there in the first place.
            with pytest.raises(NotImplementedError):
                bus.create_channel("ops", "alice", visibility="private")
        finally:
            bus.close()
