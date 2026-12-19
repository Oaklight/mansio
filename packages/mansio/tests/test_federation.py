"""Tests for federation — FederationLink cross-instance communication.

Verifies:
- Pull replication: messages flow remote → local
- Push replication: messages flow local → remote
- Bidirectional replication: messages flow both ways
- Anti-loop: bridged messages are not re-bridged (no infinite loops)
- stop_replication: messages stop flowing after stop
- route_read / route_send: on-demand proxy to remote instance
- close() cleans up all subscriptions
- replicating property reports active channels
- Invalid mode raises ValueError
- Duplicate replication raises ValueError
- Delivery gaps (#273): messages published while the target is
  unreachable, or while no bridge is running at all, are replicated
  once the bridge can reach both sides again
"""

from __future__ import annotations

import socket
import threading
import time

import pytest
from conftest import create_project_namespace
from mansio import MansioServer
from mansio.adapters import HttpAdapter
from mansio.backends import MemoryBackend
from mansio.bus import Bus
from mansio_client import MansioClient
from mansio_client.federation import FederationLink
from mansio_core.types import project_namespace_name

_FED_NS = "fed"
_FED_CHANNEL_NS = project_namespace_name(_FED_NS)
_FED_STREAMS = (
    "project:fed/shared",
    "project:fed/echo-test",
    "project:fed/meta-test",
    "project:fed/stoptest",
    "project:fed/remote-only",
    "project:fed/remote-ch",
    "project:fed/outage",
    "project:fed/backfill",
    "project:fed/resume",
)


def _prepare_bus(bus: Bus) -> None:
    """Provision the namespaced federation streams."""
    create_project_namespace(bus, _FED_NS, owner="agent-a")
    for stream in _FED_STREAMS:
        bus.ensure_channel(
            stream,
            "agent-a",
            visibility="public",
            namespace=_FED_CHANNEL_NS,
        )


def _start_server():
    """Start a MansioServer on a random port, return (url, server)."""
    bus = Bus(backend=MemoryBackend())
    _prepare_bus(bus)
    adapter = HttpAdapter(host="127.0.0.1", port=0, allow_unauthenticated=True)
    server = MansioServer(bus)
    server.add_adapter(adapter)

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    time.sleep(0.3)

    host, port = adapter.address
    url = f"http://{host}:{port}"
    return url, server


@pytest.fixture()
def two_servers():
    """Start two independent MansioServer instances, yield (url_a, url_b)."""
    url_a, server_a = _start_server()
    url_b, server_b = _start_server()

    yield url_a, url_b

    server_a.shutdown()
    server_b.shutdown()


@pytest.fixture()
def linked(two_servers):
    """Create two clients and a FederationLink, yield (link, client_a, client_b)."""
    url_a, url_b = two_servers
    client_a = MansioClient(url_a, "agent-a")
    client_b = MansioClient(url_b, "agent-b")

    link = FederationLink(
        client_a,
        client_b,
        local_instance="instance-a",
        remote_instance="instance-b",
    )

    yield link, client_a, client_b

    link.close()
    client_a.close()
    client_b.close()


# ── Replication Tests ─────────────────────────────────────────


class TestPullReplication:
    """Pull mode: remote → local."""

    def test_message_flows_remote_to_local(self, linked) -> None:
        link, client_a, client_b = linked
        link.replicate(["project:fed/shared"], mode="pull")
        time.sleep(0.5)  # let SSE connect

        # Publish on remote (instance-b)
        client_b.channel_send("project:fed/shared", "hello from b")
        time.sleep(1.0)  # let SSE deliver + bridge

        # Should appear on local (instance-a)
        msgs = client_a.channel_read("project:fed/shared", limit=10)
        bridged = [m for m in msgs if m.payload == "hello from b"]
        assert len(bridged) == 1
        assert bridged[0].metadata["bridged"] is True
        assert bridged[0].metadata["source_instance"] == "instance-b"
        assert bridged[0].metadata["original_sender"] == "agent-b"

    def test_local_message_does_not_flow_to_remote(self, linked) -> None:
        link, client_a, client_b = linked
        link.replicate(["project:fed/shared"], mode="pull")
        time.sleep(0.5)

        # Publish on local (instance-a)
        client_a.channel_send("project:fed/shared", "local only")
        time.sleep(1.0)

        # Should NOT appear on remote (instance-b)
        msgs = client_b.channel_read("project:fed/shared", limit=10)
        bridged = [m for m in msgs if m.payload == "local only"]
        assert len(bridged) == 0


class TestPushReplication:
    """Push mode: local → remote."""

    def test_message_flows_local_to_remote(self, linked) -> None:
        link, client_a, client_b = linked
        link.replicate(["project:fed/shared"], mode="push")
        time.sleep(0.5)

        # Publish on local (instance-a)
        client_a.channel_send("project:fed/shared", "hello from a")
        time.sleep(1.0)

        # Should appear on remote (instance-b)
        msgs = client_b.channel_read("project:fed/shared", limit=10)
        bridged = [m for m in msgs if m.payload == "hello from a"]
        assert len(bridged) == 1
        assert bridged[0].metadata["bridged"] is True
        assert bridged[0].metadata["source_instance"] == "instance-a"

    def test_remote_message_does_not_flow_to_local(self, linked) -> None:
        link, client_a, client_b = linked
        link.replicate(["project:fed/shared"], mode="push")
        time.sleep(0.5)

        # Publish on remote (instance-b)
        client_b.channel_send("project:fed/shared", "remote only")
        time.sleep(1.0)

        # Should NOT appear on local (instance-a)
        msgs = client_a.channel_read("project:fed/shared", limit=10)
        bridged = [m for m in msgs if m.payload == "remote only"]
        assert len(bridged) == 0


class TestBidirectionalReplication:
    """Bidirectional mode: both directions."""

    def test_messages_flow_both_ways(self, linked) -> None:
        link, client_a, client_b = linked
        link.replicate(["project:fed/shared"], mode="bidirectional")
        time.sleep(0.5)

        # Publish on remote → appears on local
        client_b.channel_send("project:fed/shared", "from b")
        time.sleep(1.0)

        msgs_a = client_a.channel_read("project:fed/shared", limit=10)
        assert any(m.payload == "from b" for m in msgs_a)

        # Publish on local → appears on remote
        client_a.channel_send("project:fed/shared", "from a")
        time.sleep(1.0)

        msgs_b = client_b.channel_read("project:fed/shared", limit=10)
        assert any(m.payload == "from a" for m in msgs_b)


# ── Anti-loop Tests ───────────────────────────────────────────


class TestAntiLoop:
    """Bridged messages must not be re-bridged."""

    def test_no_infinite_loop_bidirectional(self, linked) -> None:
        link, client_a, client_b = linked
        link.replicate(["project:fed/echo-test"], mode="bidirectional")
        time.sleep(0.5)

        # Send one message from b
        client_b.channel_send("project:fed/echo-test", "ping")
        time.sleep(2.0)  # generous wait to catch any loops

        # On instance-a: should have exactly 1 bridged copy
        msgs_a = client_a.channel_read("project:fed/echo-test", limit=100)
        pings_a = [m for m in msgs_a if m.payload == "ping"]
        assert len(pings_a) == 1
        assert pings_a[0].metadata["bridged"] is True

        # On instance-b: should have exactly 1 original (not re-bridged back)
        msgs_b = client_b.channel_read("project:fed/echo-test", limit=100)
        pings_b = [m for m in msgs_b if m.payload == "ping"]
        assert len(pings_b) == 1
        # The original should NOT have bridged metadata
        assert pings_b[0].metadata is None or not pings_b[0].metadata.get("bridged")

    def test_bridged_metadata_skipped(self, linked) -> None:
        """Manually publishing a message with bridged=True should not be forwarded."""
        link, client_a, client_b = linked
        link.replicate(["project:fed/meta-test"], mode="pull")
        time.sleep(0.5)

        # Publish an already-bridged message on remote
        client_b.channel_send(
            "project:fed/meta-test",
            "already bridged",
            metadata={"bridged": True, "source_instance": "elsewhere"},
        )
        time.sleep(1.0)

        # Should NOT appear on local
        msgs_a = client_a.channel_read("project:fed/meta-test", limit=10)
        bridged = [m for m in msgs_a if m.payload == "already bridged"]
        assert len(bridged) == 0


# ── Stop / Lifecycle Tests ────────────────────────────────────


class TestStopReplication:
    """Stopping replication halts message flow."""

    def test_stop_halts_flow(self, linked) -> None:
        link, client_a, client_b = linked
        link.replicate(["project:fed/stoptest"], mode="pull")
        time.sleep(0.5)

        # Message flows before stop
        client_b.channel_send("project:fed/stoptest", "before stop")
        time.sleep(1.0)
        msgs = client_a.channel_read("project:fed/stoptest", limit=10)
        assert any(m.payload == "before stop" for m in msgs)

        # Stop replication
        link.stop_replication(["project:fed/stoptest"])
        time.sleep(0.3)

        # Message after stop should NOT flow
        client_b.channel_send("project:fed/stoptest", "after stop")
        time.sleep(1.0)
        msgs = client_a.channel_read("project:fed/stoptest", limit=10)
        assert not any(m.payload == "after stop" for m in msgs)

    def test_stop_all(self, linked) -> None:
        link, client_a, client_b = linked
        link.replicate(["ch1", "ch2"], mode="pull")
        assert len(link.replicating) == 2

        link.stop_replication()
        assert len(link.replicating) == 0

    def test_close_stops_all(self, linked) -> None:
        link, client_a, client_b = linked
        link.replicate(["ch1"], mode="pull")
        assert len(link.replicating) == 1

        link.close()
        assert len(link.replicating) == 0


# ── Routing Tests ─────────────────────────────────────────────


class TestRouting:
    """On-demand federated routing (no replication)."""

    def test_route_read(self, linked) -> None:
        link, client_a, client_b = linked

        # Publish directly on remote
        client_b.channel_send("project:fed/remote-only", "secret data")

        # Read via routing (no local copy)
        msgs = link.route_read("project:fed/remote-only", limit=10)
        assert len(msgs) >= 1
        assert any(m.payload == "secret data" for m in msgs)

        # Should NOT be on local
        local_msgs = client_a.channel_read("project:fed/remote-only", limit=10)
        assert not any(m.payload == "secret data" for m in local_msgs)

    def test_route_send(self, linked) -> None:
        link, client_a, client_b = linked

        # Send via routing to remote
        msg_id = link.route_send("project:fed/remote-ch", "routed message")
        assert msg_id

        # Should appear on remote
        msgs = client_b.channel_read("project:fed/remote-ch", limit=10)
        assert any(m.payload == "routed message" for m in msgs)


# ── Property / Validation Tests ───────────────────────────────


class TestProperties:
    """Properties and validation."""

    def test_replicating_property(self, linked) -> None:
        link, client_a, client_b = linked
        assert link.replicating == {}

        link.replicate(["ch-x"], mode="pull")
        assert link.replicating == {"ch-x": "pull"}

        link.replicate(["ch-y"], mode="push")
        assert link.replicating == {"ch-x": "pull", "ch-y": "push"}

    def test_invalid_mode_raises(self, linked) -> None:
        link, client_a, client_b = linked
        with pytest.raises(ValueError, match="Invalid replication mode"):
            link.replicate(["ch"], mode="invalid")

    def test_duplicate_replication_raises(self, linked) -> None:
        link, client_a, client_b = linked
        link.replicate(["dup-ch"], mode="pull")
        with pytest.raises(ValueError, match="already being replicated"):
            link.replicate(["dup-ch"], mode="push")

    def test_self_loop_raises(self, two_servers) -> None:
        url_a, url_b = two_servers
        client_a = MansioClient(url_a, "loop-a")
        client_b = MansioClient(url_b, "loop-b")
        with pytest.raises(ValueError, match="must differ"):
            FederationLink(
                client_a,
                client_b,
                local_instance="same",
                remote_instance="same",
            )
        client_a.close()
        client_b.close()

    def test_instance_ids(self, linked) -> None:
        link, client_a, client_b = linked
        assert link.local_instance == "instance-a"
        assert link.remote_instance == "instance-b"

    def test_repr(self, linked) -> None:
        link, client_a, client_b = linked
        r = repr(link)
        assert "instance-a" in r
        assert "instance-b" in r
        assert "replicating=0" in r

    def test_context_manager(self, two_servers) -> None:
        url_a, url_b = two_servers
        client_a = MansioClient(url_a, "ctx-a")
        client_b = MansioClient(url_b, "ctx-b")

        with FederationLink(client_a, client_b) as link:
            link.replicate(["ctx-ch"], mode="pull")
            assert len(link.replicating) == 1

        # After exit, replication should be stopped
        assert len(link.replicating) == 0

        client_a.close()
        client_b.close()


# ── Delivery Gap Tests (#273) ─────────────────────────────────


def _free_port() -> int:
    """Reserve and release a high-numbered port, returning its number.

    Tests that restart a server need a port they can rebind, so the
    port is chosen explicitly rather than by binding to 0.
    """
    while True:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        if port > 19000:
            return port


def _start_server_on(port: int, bus: Bus | None = None):
    """Start a MansioServer on *port*, reusing *bus* if given."""
    bus = bus if bus is not None else Bus(backend=MemoryBackend())
    _prepare_bus(bus)
    adapter = HttpAdapter(host="127.0.0.1", port=port, allow_unauthenticated=True)
    server = MansioServer(bus)
    server.add_adapter(adapter)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    time.sleep(0.3)
    return server, bus


def _wait_for_payload(client: MansioClient, channel: str, payload: str, timeout: float):
    """Poll *channel* until *payload* shows up, or *timeout* elapses."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        msgs = client.channel_read(channel, limit=100)
        found = [m for m in msgs if m.payload == payload]
        if found:
            return found
        time.sleep(0.25)
    return []


def _fast_link(client_a: MansioClient, client_b: MansioClient) -> FederationLink:
    """A link whose retry and poll delays are short enough for tests."""
    return FederationLink(
        client_a,
        client_b,
        local_instance="instance-a",
        remote_instance="instance-b",
        poll_interval=1.0,
        retry_backoff=0.25,
        max_retry_backoff=1.0,
    )


class TestDeliveryGaps:
    """Messages must survive an unreachable target or an absent bridge."""

    def test_message_published_while_target_down_is_delivered(self) -> None:
        """Publishing during a target outage must not lose the message."""
        port_a, port_b = _free_port(), _free_port()
        server_a, _ = _start_server_on(port_a)
        server_b, bus_b = _start_server_on(port_b)
        client_a = MansioClient(f"http://127.0.0.1:{port_a}", "agent-a")
        client_b = MansioClient(f"http://127.0.0.1:{port_b}", "agent-b")
        link = _fast_link(client_a, client_b)
        server_b_restarted = None
        try:
            link.replicate(["project:fed/outage"], mode="push")
            time.sleep(0.5)

            server_b.shutdown()
            time.sleep(0.5)

            client_a.channel_send("project:fed/outage", "sent during outage")
            time.sleep(1.0)

            server_b_restarted, _ = _start_server_on(port_b, bus=bus_b)

            found = _wait_for_payload(client_b, "project:fed/outage", "sent during outage", 20.0)
            assert len(found) == 1
            assert found[0].metadata["bridged"] is True
            assert found[0].metadata["source_instance"] == "instance-a"
        finally:
            link.close()
            client_a.close()
            client_b.close()
            server_a.shutdown()
            (server_b_restarted or server_b).shutdown()

    def test_message_published_before_bridge_starts_is_delivered(self) -> None:
        """A bridge started after the fact must backfill what it missed."""
        url_a, server_a = _start_server()
        url_b, server_b = _start_server()
        client_a = MansioClient(url_a, "agent-a")
        client_b = MansioClient(url_b, "agent-b")
        client_a.channel_send("project:fed/backfill", "sent before the bridge existed")

        link = _fast_link(client_a, client_b)
        try:
            link.replicate(["project:fed/backfill"], mode="push")

            found = _wait_for_payload(
                client_b, "project:fed/backfill", "sent before the bridge existed", 20.0
            )
            assert len(found) == 1
            assert found[0].metadata["original_sender"] == "agent-a"
        finally:
            link.close()
            client_a.close()
            client_b.close()
            server_a.shutdown()
            server_b.shutdown()

    def test_restarted_bridge_does_not_duplicate(self) -> None:
        """A second bridge resumes from the cursor instead of re-sending."""
        url_a, server_a = _start_server()
        url_b, server_b = _start_server()
        client_a = MansioClient(url_a, "agent-a")
        client_b = MansioClient(url_b, "agent-b")
        try:
            first = _fast_link(client_a, client_b)
            first.replicate(["project:fed/resume"], mode="push")
            client_a.channel_send("project:fed/resume", "before restart")
            assert _wait_for_payload(client_b, "project:fed/resume", "before restart", 20.0)
            first.close()

            client_a.channel_send("project:fed/resume", "after restart")

            second = _fast_link(client_a, client_b)
            second.replicate(["project:fed/resume"], mode="push")
            assert _wait_for_payload(client_b, "project:fed/resume", "after restart", 20.0)
            second.close()

            msgs = client_b.channel_read("project:fed/resume", limit=100)
            assert [m.payload for m in msgs] == ["before restart", "after restart"]
        finally:
            client_a.close()
            client_b.close()
            server_a.shutdown()
            server_b.shutdown()
