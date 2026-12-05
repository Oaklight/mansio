"""Tests for _system:agents write restriction — fixes #101.

Verifies that regular scoped agent tokens get 403 when POSTing any
message type to ``_system:agents``, including the legacy
``msg_type="presence"`` announcement the SDK used to send. Presence is
now written through ``/v1/presence/heartbeat``; supertokens still bypass
the scoped authorization check.
"""

from __future__ import annotations

import threading
import time

import pytest
from mansio import MansioServer
from mansio.adapters import HttpAdapter
from mansio.backends import MemoryBackend
from mansio.bus import Bus


@pytest.fixture()
def auth_server(tmp_path):
    """Start a MansioServer with token auth enabled, yield (url, token_store)."""
    from mansio.token_store import TokenStore

    db_path = str(tmp_path / "system_ch_test.db")
    token_store = TokenStore(db_path)

    bus = Bus(backend=MemoryBackend())
    adapter = HttpAdapter(host="127.0.0.1", port=0, token_store=token_store)
    server = MansioServer(bus)
    server.add_adapter(adapter)

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    time.sleep(0.3)

    host, port = adapter.address
    url = f"http://{host}:{port}"

    yield url, token_store

    server.shutdown()


class TestSystemAgentsChannelWrite:
    """Scoped writes to _system:agents are retired (#101)."""

    def test_regular_agent_cannot_publish_arbitrary_to_system_agents(self, auth_server) -> None:
        """A scoped agent token should get 403 when publishing any type to _system:agents."""
        from mansio._vendor.httpclient import Client as HttpClient

        url, store = auth_server
        token_entry = store.create_token("milo", "Milo's token")
        token = token_entry["token"]

        http = HttpClient(headers={"Authorization": f"Bearer {token}"})
        resp = http.post(
            f"{url}/v1/publish",
            json={
                "channel": "_system:agents",
                "sender": "milo",
                "msg_type": "chat",
                "payload": "should be rejected",
            },
        )
        assert resp.status_code == 403, (
            f"Expected 403 for regular agent writing chat to _system:agents, got {resp.status_code}"
        )
        http.close()

    def test_regular_agent_cannot_announce_presence(self, auth_server) -> None:
        """The legacy msg_type=presence write is retired; presence uses heartbeat."""
        from mansio._vendor.httpclient import Client as HttpClient

        url, store = auth_server
        token_entry = store.create_token("milo", "Milo's token")
        token = token_entry["token"]

        http = HttpClient(headers={"Authorization": f"Bearer {token}"})
        resp = http.post(
            f"{url}/v1/publish",
            json={
                "channel": "_system:agents",
                "sender": "milo",
                "msg_type": "presence",
                "payload": '{"status": "online"}',
            },
        )
        assert resp.status_code == 403, (
            f"Expected 403 for presence announce to _system:agents, got {resp.status_code}"
        )
        body = resp.json()
        assert body["error"] == "Forbidden"
        assert "retired and read-only" in body["message"]
        http.close()

    def test_supertoken_can_publish_to_system_agents(self, auth_server) -> None:
        """A supertoken (user_id=NULL) should be able to write anything to _system:agents."""
        from mansio._vendor.httpclient import Client as HttpClient

        url, store = auth_server
        token_entry = store.create_token(user_id=None, label="Admin supertoken")
        token = token_entry["token"]

        http = HttpClient(headers={"Authorization": f"Bearer {token}"})
        resp = http.post(
            f"{url}/v1/publish",
            json={
                "channel": "_system:agents",
                "sender": "system",
                "msg_type": "admin-broadcast",
                "payload": "system message",
            },
        )
        assert resp.status_code == 200, (
            f"Expected 200 for supertoken writing to _system:agents, got {resp.status_code}"
        )
        http.close()

    def test_regular_agent_cannot_write_to_own_legacy_cursors(self, auth_server) -> None:
        """With a cursor table the legacy _system:cursors:{own_id} channel is closed."""
        from mansio._vendor.httpclient import Client as HttpClient

        url, store = auth_server
        token_entry = store.create_token("alice", "Alice's token")
        token = token_entry["token"]

        http = HttpClient(headers={"Authorization": f"Bearer {token}"})
        resp = http.post(
            f"{url}/v1/publish",
            json={
                "channel": "_system:cursors:alice",
                "sender": "alice",
                "msg_type": "cursor",
                "payload": "pos:42",
            },
        )
        assert resp.status_code == 403, (
            f"Expected 403: legacy cursor channels are closed (phase 3), got {resp.status_code}"
        )
        http.close()

    def test_regular_agent_cannot_write_to_registry(self, auth_server) -> None:
        """Scoped agent cannot write to _system:registry (removed)."""
        from mansio._vendor.httpclient import Client as HttpClient

        url, store = auth_server
        token_entry = store.create_token("bob", "Bob's token")
        token = token_entry["token"]

        http = HttpClient(headers={"Authorization": f"Bearer {token}"})
        resp = http.post(
            f"{url}/v1/publish",
            json={
                "channel": "_system:registry",
                "sender": "bob",
                "msg_type": "register",
                "payload": "registering",
            },
        )
        assert resp.status_code == 403, (
            f"Expected 403 for agent writing to _system:registry, got {resp.status_code}"
        )
        http.close()
