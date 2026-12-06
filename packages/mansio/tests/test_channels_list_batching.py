"""GET /v1/channels filters in a fixed number of statements and off the event loop."""

from __future__ import annotations

import asyncio
import json
import os
import statistics
import threading
import time
import urllib.error
import urllib.request

import pytest
from conftest import create_project_namespace, create_self_namespace
from mansio import MansioServer
from mansio.adapters import HttpAdapter
from mansio.backends import SQLiteBackend
from mansio.bus import Bus
from mansio.token_store import TokenStore
from mansio_core.types import ACLEntry

READER = "reader-agent"
OWNER = "owner-agent"
PROJECT_ID = "team"
NAMESPACE = "project:team"

PUBLIC = [f"{NAMESPACE}/pub-{i:02d}" for i in range(40)]
REGISTERED = [f"{NAMESPACE}/regpub-{i:02d}" for i in range(10)]
PRIVATE_ACL = [f"{NAMESPACE}/privacl-{i:02d}" for i in range(10)]
SELF_HIDDEN = ["self:owner-agent/notebook", "self:owner-agent/memory"]

VISIBLE = PUBLIC + REGISTERED + PRIVATE_ACL + ["dm:owner-agent:reader-agent"]
HIDDEN_DENIED = [f"{NAMESPACE}/privnone-{i:02d}" for i in range(5)] + SELF_HIDDEN
HIDDEN = HIDDEN_DENIED + ["dm:owner-agent:third-agent"]


@pytest.fixture()
def listing_server(tmp_path):
    bus = Bus(backend=SQLiteBackend(str(tmp_path / "listing.db")))
    namespace = create_project_namespace(bus, PROJECT_ID, owner=OWNER)
    # The template streams are not part of this accounting test; remove them
    # so only the channels built below contribute a lookup.
    for stream in ("coordination", "tasks", "reviews", "decisions"):
        bus.delete_channel(f"{namespace.name}/{stream}")

    for name in PUBLIC:
        bus.create_channel(name, OWNER, namespace=NAMESPACE)
        bus.publish(name, OWNER, "chat", "x")
    for name in REGISTERED:
        bus.create_channel(name, OWNER, visibility="public", namespace=NAMESPACE)
        bus.publish(name, OWNER, "chat", "x")
    for name in PRIVATE_ACL:
        bus.create_channel(name, OWNER, visibility="private", namespace=NAMESPACE)
        bus.add_acl_entry(
            ACLEntry(
                channel=name,
                user_id=READER,
                permission="read",
                granted_at="2026-01-01T00:00:00+00:00",
                granted_by=OWNER,
            )
        )
        bus.publish(name, OWNER, "chat", "x")
    for name in HIDDEN_DENIED[:5]:
        bus.create_channel(name, OWNER, visibility="private", namespace=NAMESPACE)
        bus.publish(name, OWNER, "chat", "x")
    create_self_namespace(bus, OWNER)
    for name in SELF_HIDDEN:
        bus.publish(name, OWNER, "chat", "x")
    bus.publish("dm:owner-agent:reader-agent", OWNER, "chat", "x")
    bus.publish("dm:owner-agent:third-agent", OWNER, "chat", "x")

    store = TokenStore(str(tmp_path / "tokens.db"))
    token = store.create_token(user_id=READER, label="reader")["token"]
    adapter = HttpAdapter(host="127.0.0.1", port=0, token_store=store)
    server = MansioServer(bus)
    server.add_adapter(adapter)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    for _ in range(100):
        if adapter.address[1]:
            break
        time.sleep(0.02)
    url = f"http://{adapter.address[0]}:{adapter.address[1]}"
    yield url, bus, token
    server.shutdown()
    bus.close()


def _get(url: str, token: str, path: str) -> tuple[int, str]:
    request = urllib.request.Request(url + path, headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, response.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode()


def _channel_statements(bus: Bus, call) -> list[str]:
    statements: list[str] = []
    bus._backend._conn.set_trace_callback(statements.append)
    try:
        call()
    finally:
        bus._backend._conn.set_trace_callback(None)
    return [
        statement
        for statement in statements
        if "FROM channels" in statement
        or "channel_acl" in statement
        or "FROM messages" in statement
    ]


def _listing_statements() -> int:
    """Four bulk queries plus one fallback lookup per denied stream.

    The bulk queries are the listing itself, the channel-metadata rows, one
    batched ACL lookup, and one batched access check. A stream denied there
    falls back once to its namespace ACL, which needs its metadata row; that
    is one single-row ``channels`` lookup per denied stream, never one per
    visible stream.
    """
    return 4 + len(HIDDEN_DENIED)


def test_detail_listing_uses_a_fixed_number_of_statements(listing_server) -> None:
    url, bus, token = listing_server
    seen: dict[str, str] = {}

    def call() -> None:
        status, body = _get(url, token, "/v1/channels?detail=true")
        seen["body"] = body
        assert status == 200, body

    statements = _channel_statements(bus, call)

    assert len(statements) == _listing_statements(), statements
    assert sum("GROUP BY channel" in statement for statement in statements) == 1
    assert sum("FROM channels WHERE name IN" in statement for statement in statements) == 1
    assert sum("FROM channels ORDER BY name" in statement for statement in statements) == 1
    assert sum("FROM channel_acl WHERE (user_id" in statement for statement in statements) == 1
    # Only the streams denied by the bulk query need a single-row lookup.
    assert sum("FROM channels WHERE name = " in statement for statement in statements) == len(
        HIDDEN_DENIED
    ), statements

    names = {channel["name"] for channel in json.loads(seen["body"])["channels"]}
    assert names == set(VISIBLE)


def test_plain_listing_uses_a_fixed_number_of_statements(listing_server) -> None:
    url, bus, token = listing_server
    seen: dict[str, str] = {}

    def call() -> None:
        status, body = _get(url, token, "/v1/channels")
        seen["body"] = body
        assert status == 200, body

    statements = _channel_statements(bus, call)

    assert len(statements) == _listing_statements(), statements
    assert sum("SELECT DISTINCT channel" in statement for statement in statements) == 1
    assert sum("FROM channels WHERE name IN" in statement for statement in statements) == 1
    assert sum("FROM channels ORDER BY name" in statement for statement in statements) == 1
    assert sum("FROM channel_acl WHERE (user_id" in statement for statement in statements) == 1
    assert sum("FROM channels WHERE name = " in statement for statement in statements) == len(
        HIDDEN_DENIED
    ), statements
    assert set(json.loads(seen["body"])["channels"]) == set(VISIBLE)


def test_filter_runs_off_the_event_loop(listing_server) -> None:
    url, bus, token = listing_server
    original = bus.check_access_many
    observed: dict[str, bool] = {}

    def wrapper(channels, user_id, required="read"):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            observed["on_event_loop"] = False
        else:
            observed["on_event_loop"] = True
        return original(channels, user_id, required)

    bus.check_access_many = wrapper
    try:
        status, body = _get(url, token, "/v1/channels?detail=true")
        assert status == 200, body
    finally:
        bus.check_access_many = original

    assert observed.get("on_event_loop") is False


@pytest.mark.skipif(
    os.environ.get("MANSIO_PERF_TESTS") != "1",
    reason="timing regression; set MANSIO_PERF_TESTS=1 to run",
)
def test_listing_does_not_block_concurrent_requests(listing_server) -> None:
    url, bus, token = listing_server
    for i in range(600):
        bus.publish(f"{NAMESPACE}/mass-{i:04d}", OWNER, "chat", "x")

    def probe() -> list[float]:
        latencies = []
        for _ in range(8):
            start = time.perf_counter()
            _get(url, token, "/v1/presence")
            latencies.append((time.perf_counter() - start) * 1000)
        return latencies

    baseline = probe()
    during: list[float] = []
    box: dict[str, float] = {}

    def listing() -> None:
        start = time.perf_counter()
        _get(url, token, "/v1/channels?detail=true")
        box["ms"] = (time.perf_counter() - start) * 1000

    thread = threading.Thread(target=listing)
    thread.start()
    time.sleep(0.005)
    during.extend(probe())
    thread.join()

    baseline_p95 = sorted(baseline)[int(len(baseline) * 0.95) - 1]
    during_p95 = sorted(during)[int(len(during) * 0.95) - 1]
    assert during_p95 < max(20.0, baseline_p95 * 3), (baseline, during, box)
    assert statistics.median(during) < max(10.0, statistics.median(baseline) * 3)
