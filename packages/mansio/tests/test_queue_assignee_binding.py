"""``assignee`` is bound to the caller's identity for scoped tokens (T2c)."""

from __future__ import annotations

import http.client
import json
import urllib.parse

_TASK_META = {"kind": "task", "project": "mansio", "schema_version": 1}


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
    url, store, _bus, _server = mansio_server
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
            "channel": "lane",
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
            {"channel": "lane", "assignee": "worker-a"},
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
            {"channel": "lane", "assignee": "worker-a"},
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
            {"channel": "lane", "assignee": "worker-b"},
        )

        assert (status, data) == (200, {"claimed": False})
        assert _state(url, tok["super"], task)["status"] == "unclaimed"

    def test_privileged_token_may_dispatch_for_any_assignee(self, mansio_server) -> None:
        url, tok, task = _setup(mansio_server)

        status, data = _req(
            f"{url}/v1/queue/claim",
            "POST",
            tok["super"],
            {"channel": "lane", "claimed_by": "dispatcher", "assignee": "worker-a"},
        )

        assert status == 200, data
        assert data["result"]["message"]["id"] == task
        assert data["result"]["claimed_by"] == "dispatcher"
