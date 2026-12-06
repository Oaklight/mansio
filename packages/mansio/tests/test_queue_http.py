"""Tests for queue HTTP endpoints (/v1/queue/*).

Covers:
- GET  /v1/queue/status — queue status of a message (issue #145)
- POST /v1/queue/claim  — canonical claim path
- POST /v1/queue/ack    — canonical ack path

"""

from __future__ import annotations

import threading
import time

import pytest
from conftest import create_project_namespace
from mansio._vendor.httpclient import Client as HttpClient
from mansio.adapters import HttpAdapter
from mansio.backends import MemoryBackend
from mansio.bus import Bus
from mansio.server import MansioServer
from mansio_core.types import project_namespace_name

QUEUE_NAMESPACE = "queue"
QUEUE_NS = project_namespace_name(QUEUE_NAMESPACE)


@pytest.fixture()
def server_url():
    """A no-auth server whose public streams live in one namespace."""
    bus = Bus(backend=MemoryBackend())
    create_project_namespace(bus, QUEUE_NAMESPACE, owner="admin")
    for stream in ("claim-test", "ack-test", "other-lane", "jobs"):
        bus.create_channel(
            f"{QUEUE_NS}/{stream}",
            "admin",
            visibility="public",
            stream_type="queue",
            namespace=QUEUE_NS,
        )
    bus.create_channel(
        f"{QUEUE_NS}/chat",
        "admin",
        visibility="public",
        stream_type="log",
        namespace=QUEUE_NS,
    )

    adapter = HttpAdapter(host="127.0.0.1", port=0, allow_unauthenticated=True)
    server = MansioServer(bus)
    server.add_adapter(adapter)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    for _ in range(100):
        if adapter.address[1]:
            break
        time.sleep(0.02)
    host, port = adapter.address
    yield f"http://{host}:{port}"
    server.shutdown()
    bus.close()


def _publish_queue_msg(http: HttpClient, url: str, channel: str = f"{QUEUE_NS}/jobs") -> str:
    """Publish a queue message and return the message_id."""
    resp = http.post(
        f"{url}/v1/publish",
        json={
            "channel": channel,
            "sender": "admin",
            "msg_type": "task",
            "payload": "do stuff",
            "queue": True,
        },
    )
    assert resp.status_code == 200
    return resp.json()["message_id"]


def _publish_regular_msg(http: HttpClient, url: str, channel: str = "project:queue/chat") -> str:
    """Publish a regular (non-queue) message and return the message_id."""
    resp = http.post(
        f"{url}/v1/publish",
        json={
            "channel": channel,
            "sender": "admin",
            "msg_type": "text",
            "payload": "hello world",
        },
    )
    assert resp.status_code == 200
    return resp.json()["message_id"]


class TestQueueStatus:
    """GET /v1/queue/status endpoint."""

    def test_queue_status_unclaimed(self, server_url: str) -> None:
        http = HttpClient()
        msg_id = _publish_queue_msg(http, server_url)

        resp = http.get(f"{server_url}/v1/queue/status?message_id={msg_id}")
        assert resp.status_code == 200
        data = resp.json()
        assert data["found"] is True
        assert data["status"]["status"] == "unclaimed"
        http.close()

    def test_queue_status_claimed(self, server_url: str) -> None:
        http = HttpClient()
        msg_id = _publish_queue_msg(http, server_url)

        # Claim the message
        resp = http.post(
            f"{server_url}/v1/queue/claim",
            json={"channel": "project:queue/jobs", "claimed_by": "worker-1"},
        )
        assert resp.status_code == 200
        assert resp.json()["claimed"] is True

        # Check status
        resp = http.get(f"{server_url}/v1/queue/status?message_id={msg_id}")
        assert resp.status_code == 200
        data = resp.json()
        assert data["found"] is True
        assert data["status"]["status"] == "claimed"
        assert data["status"]["claimed_by"] == "worker-1"
        http.close()

    def test_queue_status_completed(self, server_url: str) -> None:
        http = HttpClient()
        _publish_queue_msg(http, server_url)

        claim_resp = http.post(
            f"{server_url}/v1/queue/claim",
            json={"channel": "project:queue/jobs", "claimed_by": "worker"},
        )
        assert claim_resp.json()["claimed"] is True
        claimed_id = claim_resp.json()["result"]["message"]["id"]

        ack_resp = http.post(
            f"{server_url}/v1/queue/ack",
            json={"message_id": claimed_id, "claimed_by": "worker"},
        )
        assert ack_resp.json()["acked"] is True

        resp = http.get(f"{server_url}/v1/queue/status?message_id={claimed_id}")
        assert resp.status_code == 200
        data = resp.json()
        assert data["found"] is True
        assert data["status"]["status"] == "completed"
        assert data["status"]["claimed_by"] == "worker"
        http.close()

    def test_queue_status_not_queue(self, server_url: str) -> None:
        http = HttpClient()
        msg_id = _publish_regular_msg(http, server_url)

        resp = http.get(f"{server_url}/v1/queue/status?message_id={msg_id}")
        assert resp.status_code == 404
        data = resp.json()
        assert data["error"] == "Not Found"
        http.close()

    def test_queue_status_missing_param(self, server_url: str) -> None:
        http = HttpClient()

        resp = http.get(f"{server_url}/v1/queue/status")
        assert resp.status_code == 400
        data = resp.json()
        assert data["error"] == "Bad Request"
        assert "message_id" in data["message"]
        http.close()


class TestQueueClaimNewPath:
    """POST /v1/queue/claim canonical path."""

    def test_queue_claim_new_path(self, server_url: str) -> None:
        http = HttpClient()
        _publish_queue_msg(http, server_url, channel="project:queue/claim-test")

        resp = http.post(
            f"{server_url}/v1/queue/claim",
            json={"channel": "project:queue/claim-test", "claimed_by": "worker-1"},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["claimed"] is True
        assert data["result"]["claimed_by"] == "worker-1"
        http.close()


class TestQueueAckNewPath:
    """POST /v1/queue/ack canonical path."""

    def test_queue_ack_new_path(self, server_url: str) -> None:
        http = HttpClient()
        _publish_queue_msg(http, server_url, channel="project:queue/ack-test")

        # Claim first
        resp = http.post(
            f"{server_url}/v1/queue/claim",
            json={"channel": "project:queue/ack-test", "claimed_by": "worker-1"},
        )
        assert resp.status_code == 200
        msg_id = resp.json()["result"]["message"]["id"]

        # Ack via new path
        resp = http.post(
            f"{server_url}/v1/queue/ack",
            json={"message_id": msg_id, "claimed_by": "worker-1"},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["acked"] is True
        assert data["result"]["status"] == "completed"
        http.close()


class TestQueueClaimSelectors:
    """POST /v1/queue/claim with ``message_id`` / ``assignee`` and ``acked_at``."""

    @staticmethod
    def _publish_task(
        http: HttpClient, url: str, assignee: str, channel: str = "project:queue/jobs"
    ) -> str:
        resp = http.post(
            f"{url}/v1/publish",
            json={
                "channel": channel,
                "sender": "admin",
                "msg_type": "task",
                "payload": f"for {assignee}",
                "queue": True,
                "metadata": {
                    "kind": "task",
                    "project": "mansio",
                    "task": f"t-{assignee}",
                    "assignee": assignee,
                    "schema_version": 1,
                },
            },
        )
        assert resp.status_code == 200, resp.text
        return resp.json()["message_id"]

    def test_claim_by_message_id(self, server_url: str) -> None:
        http = HttpClient()
        _publish_queue_msg(http, server_url)
        second = _publish_queue_msg(http, server_url)

        resp = http.post(
            f"{server_url}/v1/queue/claim",
            json={"channel": "project:queue/jobs", "claimed_by": "w", "message_id": second},
        )

        data = resp.json()
        assert data["claimed"] is True
        assert data["result"]["message"]["id"] == second
        http.close()

    def test_message_id_in_another_channel_is_not_claimed(self, server_url: str) -> None:
        http = HttpClient()
        elsewhere = _publish_queue_msg(http, server_url, channel="project:queue/other-lane")
        _publish_queue_msg(http, server_url)

        resp = http.post(
            f"{server_url}/v1/queue/claim",
            json={"channel": "project:queue/jobs", "claimed_by": "w", "message_id": elsewhere},
        )

        assert resp.json() == {"claimed": False}
        status = http.get(f"{server_url}/v1/queue/status?message_id={elsewhere}").json()
        assert status["status"]["status"] == "unclaimed"
        http.close()

    def test_claim_by_assignee_never_returns_another_assignees_task(self, server_url: str) -> None:
        http = HttpClient()
        a = self._publish_task(http, server_url, "a")
        b = self._publish_task(http, server_url, "b")

        resp = http.post(
            f"{server_url}/v1/queue/claim",
            json={"channel": "project:queue/jobs", "claimed_by": "b", "assignee": "b"},
        )
        assert resp.json()["result"]["message"]["id"] == b

        again = http.post(
            f"{server_url}/v1/queue/claim",
            json={"channel": "project:queue/jobs", "claimed_by": "b", "assignee": "b"},
        )
        assert again.json() == {"claimed": False}
        status = http.get(f"{server_url}/v1/queue/status?message_id={a}").json()
        assert status["status"]["status"] == "unclaimed"
        http.close()

    def test_selectors_must_be_strings(self, server_url: str) -> None:
        http = HttpClient()
        for field in ("message_id", "assignee"):
            resp = http.post(
                f"{server_url}/v1/queue/claim",
                json={"channel": "project:queue/jobs", "claimed_by": "w", field: 7},
            )
            assert resp.status_code == 400
            assert field in resp.text
        http.close()

    def test_blank_selector_is_rejected_and_claims_nothing(self, server_url: str) -> None:
        http = HttpClient()
        a = self._publish_task(http, server_url, "a")
        for field in ("message_id", "assignee"):
            resp = http.post(
                f"{server_url}/v1/queue/claim",
                json={"channel": "project:queue/jobs", "claimed_by": "b", field: ""},
            )
            assert resp.status_code == 400
            assert "must not be blank" in resp.text
        status = http.get(f"{server_url}/v1/queue/status?message_id={a}").json()
        assert status["status"]["status"] == "unclaimed"
        http.close()

    def test_ack_and_status_expose_acked_at(self, server_url: str) -> None:
        http = HttpClient()
        msg_id = _publish_queue_msg(http, server_url)
        claimed = http.post(
            f"{server_url}/v1/queue/claim",
            json={"channel": "project:queue/jobs", "claimed_by": "w"},
        ).json()
        assert "acked_at" not in claimed["result"]
        pending = http.get(f"{server_url}/v1/queue/status?message_id={msg_id}").json()
        assert pending["status"]["acked_at"] is None

        acked = http.post(
            f"{server_url}/v1/queue/ack", json={"message_id": msg_id, "claimed_by": "w"}
        ).json()
        assert acked["acked"] is True
        assert acked["result"]["acked_at"]

        done = http.get(f"{server_url}/v1/queue/status?message_id={msg_id}").json()
        assert done["status"]["status"] == "completed"
        assert done["status"]["acked_at"] == acked["result"]["acked_at"]
        http.close()
