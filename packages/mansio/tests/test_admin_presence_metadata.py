"""The admin roster and user detail show a user's presence metadata."""

from __future__ import annotations

import pytest
from mansio._vendor.httpclient import Client as HttpClient
from mansio.admin.server import AdminServer
from mansio.backends import MemoryBackend
from mansio.bus import Bus
from mansio.token_store import TokenStore


@pytest.fixture()
def admin_api(tmp_path):
    store = TokenStore(str(tmp_path / "t.db"))
    store.create_token("agent-alice")
    store.create_token("agent-bob")
    bus = Bus(backend=MemoryBackend())
    admin = AdminServer(bus, port=0, token_store=store)
    info = admin.start()
    yield info.url, bus
    admin.stop()
    bus.close()


def test_roster_and_detail_carry_presence_metadata(admin_api):
    url, bus = admin_api
    meta = {"display_name": "Alice", "runtime": "claude", "pid": 7, "tmux": {"pane": "%3"}}
    bus.heartbeat("agent-alice", meta)
    http = HttpClient()
    roster = {u["user_id"]: u for u in http.get(f"{url}/api/users").json()["users"]}
    assert roster["agent-alice"]["presence_metadata"] == meta
    assert roster["agent-bob"]["presence_metadata"] is None  # never seen
    detail = http.get(f"{url}/api/users/agent-alice").json()
    assert detail["presence_metadata"] == meta and detail["status"] == "online"
    assert http.get(f"{url}/api/users/agent-bob").json()["presence_metadata"] is None
    http.close()


def test_cleared_metadata_is_null_and_empty_is_kept(admin_api):
    url, bus = admin_api
    http = HttpClient()
    bus.heartbeat("agent-alice", None)
    assert http.get(f"{url}/api/users/agent-alice").json()["presence_metadata"] is None
    bus.heartbeat("agent-alice", {})
    assert http.get(f"{url}/api/users/agent-alice").json()["presence_metadata"] == {}
    http.close()
