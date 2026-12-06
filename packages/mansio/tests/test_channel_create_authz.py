"""Authorization for ``POST /v1/channels`` under namespaces.

Every policy stream is ``<namespace>/<stream>``.  Creating one requires the
namespace owner or a ``manage`` grant on the namespace.  ``self`` namespaces
are owner-only.  Supertokens and no-auth mode keep creating with an explicit
owner.  The legacy ``notebook:`` / ``memory:`` prefixes are gone.
"""

from __future__ import annotations

import http.client
import json
import urllib.parse

import pytest
from conftest import create_project_namespace, create_self_namespace, http_create_namespace
from mansio.authz import ChannelAuthorizer
from mansio.backends import MemoryBackend
from mansio.bus import Bus


def _req(url: str, method: str = "GET", token: str | None = None, body: dict | None = None):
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


def _namespace(
    url: str,
    token: str | None,
    *,
    template: str = "project",
    name: str | None = None,
    owner: str | None = None,
) -> tuple[int, dict]:
    return http_create_namespace(url, token, template=template, name=name, owner=owner)


def _create(url: str, token: str | None, name: str, **extra) -> tuple[int, dict]:
    stream_type = "record" if name.startswith("self:") else "log"
    body = {"name": name, "type": stream_type, **extra}
    return _req(f"{url}/v1/channels", "POST", token, body)


def _publish(url: str, token: str, user: str, channel: str) -> tuple[int, dict]:
    body = {"channel": channel, "sender": user, "msg_type": "text", "payload": "hello"}
    return _req(f"{url}/v1/publish", "POST", token, body)


class TestChannelTypeRequired:
    def test_missing_type_is_a_client_error(self, mansio_server) -> None:
        url, store, _bus, _server = mansio_server
        tokens = _tokens(store)

        status, data = _req(f"{url}/v1/channels", "POST", tokens["alice"], {"name": "team"})

        assert status == 400, data
        assert "type" in data["message"]


class TestScopedTokenIsDenied:
    @pytest.mark.parametrize("channel", ["notebook:bob", "memory:bob"])
    def test_legacy_private_prefixes_are_rejected(self, mansio_server, channel) -> None:
        url, store, bus, _server = mansio_server
        tokens = _tokens(store)

        status, data = _create(url, tokens["eve"], channel)

        assert status == 400, data
        assert "not registered" in data["message"]
        assert bus.get_channel_meta(channel) is None

    def test_plain_names_are_rejected(self, mansio_server) -> None:
        url, store, bus, _server = mansio_server
        tokens = _tokens(store)

        status, data = _create(url, tokens["eve"], "team")

        assert status == 400, data
        assert "<namespace>/<stream>" in data["message"]
        assert bus.get_channel_meta("team") is None

    def test_stranger_cannot_create_in_another_namespace(self, mansio_server) -> None:
        url, store, bus, _server = mansio_server
        tokens = _tokens(store)
        assert _namespace(url, tokens["alice"], name="team")[0] == 201

        status, data = _create(url, tokens["eve"], "project:team/ops")

        assert status == 403, data
        assert (
            data["message"] == "Token for 'eve' cannot create streams in namespace 'project:team'"
        )
        assert bus.get_channel_meta("project:team/ops") is None

    def test_stranger_cannot_create_in_another_self_namespace(self, mansio_server) -> None:
        url, store, bus, _server = mansio_server
        tokens = _tokens(store)
        assert _namespace(url, tokens["bob"], template="self")[0] == 201

        status, data = _create(url, tokens["eve"], "self:bob/diary", type="record")

        assert status == 403, data
        assert bus.get_channel_meta("self:bob/diary") is None

    def test_scoped_token_cannot_create_system_channel(self, mansio_server) -> None:
        url, store, bus, _server = mansio_server
        tokens = _tokens(store)

        status, data = _create(url, tokens["eve"], "_system:ops")

        assert status == 403, data
        assert data["message"] == "Channel '_system:ops' is reserved for system use"
        assert bus.get_channel_meta("_system:ops") is None

    def test_scoped_token_cannot_create_broadcast_topic(self, mansio_server) -> None:
        url, store, bus, _server = mansio_server
        tokens = _tokens(store)

        status, data = _create(url, tokens["eve"], "broadcast:news")

        assert status == 403, data
        assert data["message"] == ("Channel 'broadcast:news' is reserved for its first publisher")
        assert bus.get_channel_meta("broadcast:news") is None

    def test_denied_create_then_first_publish_claims_the_topic(self, mansio_server) -> None:
        url, store, bus, _server = mansio_server
        tokens = _tokens(store)

        assert _create(url, tokens["eve"], "broadcast:news")[0] == 403

        status, data = _publish(url, tokens["eve"], "eve", "broadcast:news")

        assert status == 200, data
        meta = bus.get_channel_meta("broadcast:news")
        assert meta is not None
        assert meta.owner == "eve"

    def test_malformed_dm_stays_a_client_error(self, mansio_server) -> None:
        url, store, _bus, _server = mansio_server
        tokens = _tokens(store)

        status, data = _create(url, tokens["alice"], "dm:alice")

        assert status == 400, data
        assert "Invalid dm channel name" in data["message"]


class TestScopedTokenIsAllowed:
    def test_owner_can_create_a_stream_in_own_namespace(self, mansio_server) -> None:
        url, store, bus, _server = mansio_server
        tokens = _tokens(store)
        assert _namespace(url, tokens["alice"], name="team")[0] == 201

        status, data = _create(url, tokens["alice"], "project:team/ops")

        assert status == 201, data
        assert data["channel"]["owner"] == "alice"
        assert data["channel"]["namespace"] == "project:team"
        assert bus.get_channel_meta("project:team/ops") is not None

    def test_owner_can_create_own_self_stream(self, mansio_server) -> None:
        url, store, bus, _server = mansio_server
        tokens = _tokens(store)
        assert _namespace(url, tokens["bob"], template="self")[0] == 201

        status, data = _create(url, tokens["bob"], "self:bob/diary", type="record")

        assert status == 201, data
        assert data["channel"]["owner"] == "bob"
        assert data["channel"]["type"] == "record"
        assert bus.get_channel_meta("self:bob/diary") is not None


class TestUnscopedCallersBypass:
    def test_supertoken_can_create_a_namespaced_stream(self, mansio_server) -> None:
        url, store, bus, _server = mansio_server
        supertoken = store.create_token(user_id=None, label="super")["token"]
        assert _namespace(url, supertoken, name="team", owner="operator")[0] == 201

        status, data = _create(url, supertoken, "project:team/ops", owner="operator")

        assert status == 201, data
        assert data["channel"]["owner"] == "operator"
        assert bus.get_channel_meta("project:team/ops") is not None

    def test_supertoken_create_requires_an_explicit_owner(self, mansio_server) -> None:
        url, store, _bus, _server = mansio_server
        supertoken = store.create_token(user_id=None, label="super")["token"]

        status, data = _create(url, supertoken, "project:team/ops")

        assert status == 400, data
        assert data["message"] == "'owner' is required for supertoken/no-auth"

    def test_no_auth_mode_can_create_a_namespaced_stream(self, server_url) -> None:
        assert _namespace(server_url, None, name="team", owner="alice")[0] == 201

        status, data = _create(server_url, None, "project:team/ops", owner="alice")

        assert status == 201, data
        assert data["channel"]["owner"] == "alice"


class TestRuleParityWithPublish:
    """Create and publish must agree on namespaced streams."""

    @pytest.mark.parametrize(
        "channel,user,allowed",
        [
            ("project:team/coordination", "alice", True),
            ("project:team/coordination", "bob", False),
            ("self:bob/notebook", "bob", True),
            ("self:bob/notebook", "eve", False),
        ],
    )
    def test_create_and_publish_agree(self, channel, user, allowed) -> None:
        bus = Bus(backend=MemoryBackend())
        create_project_namespace(bus, "team", "alice")
        create_self_namespace(bus, "bob")
        authorizer = ChannelAuthorizer(bus)

        assert authorizer.can_create_channel(user, channel) is allowed
        assert authorizer.can_publish(user, channel) is allowed

    def test_broadcast_creation_is_stricter_than_publish(self) -> None:
        """Publish auto-creates the topic with the publisher as owner, so a
        scoped token may claim it that way; creating it directly may not."""
        bus = Bus(backend=MemoryBackend())
        authorizer = ChannelAuthorizer(bus)

        assert authorizer.can_publish("eve", "broadcast:news")
        assert not authorizer.can_create_channel("eve", "broadcast:news")
