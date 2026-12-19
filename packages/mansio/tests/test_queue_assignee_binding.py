"""``assignee`` is bound to the caller's identity for scoped tokens (T2c)."""

from __future__ import annotations

import http.client
import json
import urllib.parse

from conftest import create_project_namespace

_TASK_META = {"kind": "task", "project": "mansio", "schema_version": 1}
_LANE = "project:queue/lane"


def _req(url: str, method: str, token: str, body: dict | None = None):
    parsed = urllib.parse.urlparse(url)
    conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=5)
    headers = {"Authorization": f"Bearer {token}"}
    raw = None
    if body is not None:
        raw = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    conn.request(method, parsed.path + (f"?{parsed.query}" if parsed.query else ""), raw, headers)
    resp = conn.getresponse()
    data = json.loads(resp.read().decode() or "{}")
    conn.close()
    return resp.status, data


def _setup(mansio_server):
    url, store, bus, _server = mansio_server
    create_project_namespace(bus, "queue", owner="dispatcher")
    bus.create_channel(
        _LANE,
        "dispatcher",
        visibility="public",
        stream_type="queue",
        namespace="project:queue",
    )
    tok = {
        user: store.create_token(user_id=user, label=user)["token"]
        for user in ("worker-a", "worker-b")
    }
    tok["super"] = store.create_token(label="dispatcher")["token"]
    status, data = _req(
        f"{url}/v1/publish",
        "POST",
        tok["super"],
        {
            "channel": _LANE,
            "sender": "dispatcher",
            "msg_type": "task",
            "payload": "for a",
            "queue": True,
            "metadata": {**_TASK_META, "task": "t1", "assignee": "worker-a"},
        },
    )
    assert status == 200, data
    return url, tok, data["message_id"]


def _state(url: str, token: str, message_id: str) -> dict:
    status, data = _req(f"{url}/v1/queue/status?message_id={message_id}", "GET", token)
    assert status == 200, data
    return data["status"]


class TestAssigneeBinding:
    def test_scoped_user_cannot_claim_another_assignees_task(self, mansio_server) -> None:
        url, tok, task = _setup(mansio_server)

        status, data = _req(
            f"{url}/v1/queue/claim",
            "POST",
            tok["worker-b"],
            {"channel": _LANE, "assignee": "worker-a"},
        )

        assert status == 403, data
        assert "another user" in data["message"]
        assert _state(url, tok["super"], task)["status"] == "unclaimed"

    def test_scoped_user_claims_its_own_assignment(self, mansio_server) -> None:
        url, tok, task = _setup(mansio_server)

        status, data = _req(
            f"{url}/v1/queue/claim",
            "POST",
            tok["worker-a"],
            {"channel": _LANE, "assignee": "worker-a"},
        )

        assert status == 200, data
        assert data["claimed"] is True
        assert data["result"]["message"]["id"] == task
        assert data["result"]["claimed_by"] == "worker-a"

    def test_scoped_user_naming_itself_finds_nothing_of_anothers(self, mansio_server) -> None:
        url, tok, task = _setup(mansio_server)

        status, data = _req(
            f"{url}/v1/queue/claim",
            "POST",
            tok["worker-b"],
            {"channel": _LANE, "assignee": "worker-b"},
        )

        assert (status, data) == (200, {"claimed": False})
        assert _state(url, tok["super"], task)["status"] == "unclaimed"

    def test_privileged_token_may_dispatch_for_any_assignee(self, mansio_server) -> None:
        url, tok, task = _setup(mansio_server)

        status, data = _req(
            f"{url}/v1/queue/claim",
            "POST",
            tok["super"],
            {"channel": _LANE, "claimed_by": "dispatcher", "assignee": "worker-a"},
        )

        assert status == 200, data
        assert data["result"]["message"]["id"] == task
        assert data["result"]["claimed_by"] == "dispatcher"


def _publish(url: str, token: str, payload: str, metadata: dict | None = None) -> str:
    body = {
        "channel": _LANE,
        "sender": "dispatcher",
        "msg_type": "task",
        "payload": payload,
        "queue": True,
    }
    if metadata is not None:
        body["metadata"] = metadata
    status, data = _req(f"{url}/v1/publish", "POST", token, body)
    assert status == 200, data
    return data["message_id"]


class TestOwnership:
    """The default and ``message_id`` claims never take another user's task."""

    def test_default_claim_skips_a_foreign_task(self, mansio_server) -> None:
        url, tok, task = _setup(mansio_server)

        status, data = _req(f"{url}/v1/queue/claim", "POST", tok["worker-b"], {"channel": _LANE})

        assert (status, data) == (200, {"claimed": False})
        assert _state(url, tok["super"], task)["status"] == "unclaimed"

    def test_default_claim_takes_an_unassigned_task_past_a_foreign_one(self, mansio_server) -> None:
        url, tok, task = _setup(mansio_server)
        free = _publish(url, tok["super"], "anyone")

        status, data = _req(f"{url}/v1/queue/claim", "POST", tok["worker-b"], {"channel": _LANE})

        assert status == 200, data
        assert data["result"]["message"]["id"] == free
        assert _state(url, tok["super"], task)["status"] == "unclaimed"

    def test_message_id_of_a_foreign_task_is_refused_like_a_missing_one(
        self, mansio_server
    ) -> None:
        url, tok, task = _setup(mansio_server)

        refused = _req(
            f"{url}/v1/queue/claim",
            "POST",
            tok["worker-b"],
            {"channel": _LANE, "message_id": task},
        )
        missing = _req(
            f"{url}/v1/queue/claim",
            "POST",
            tok["worker-b"],
            {"channel": _LANE, "message_id": "no-such-message"},
        )

        assert refused == missing == (200, {"claimed": False})
        assert _state(url, tok["super"], task)["status"] == "unclaimed"

    def test_assigned_worker_claims_by_id_and_by_default(self, mansio_server) -> None:
        url, tok, task = _setup(mansio_server)

        by_id = _req(
            f"{url}/v1/queue/claim",
            "POST",
            tok["worker-a"],
            {"channel": _LANE, "message_id": task},
        )
        assert by_id[0] == 200 and by_id[1]["result"]["message"]["id"] == task

        other = _publish(
            url, tok["super"], "also a", {**_TASK_META, "task": "t2", "assignee": "worker-a"}
        )
        default = _req(f"{url}/v1/queue/claim", "POST", tok["worker-a"], {"channel": _LANE})
        assert default[0] == 200 and default[1]["result"]["message"]["id"] == other

    def test_privileged_token_claims_any_task_by_id_and_by_default(self, mansio_server) -> None:
        url, tok, task = _setup(mansio_server)

        by_default = _req(
            f"{url}/v1/queue/claim",
            "POST",
            tok["super"],
            {"channel": _LANE, "claimed_by": "dispatcher"},
        )
        assert by_default[0] == 200
        assert by_default[1]["result"]["message"]["id"] == task
