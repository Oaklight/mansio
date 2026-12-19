"""Wire-level parity guard for the M6c operations migration.

Each test observes HTTP only.  The behaviour pinned here — the identity the
server derives from the token, the visibility and manage gates, and the
denial bodies that avoid confirming a private object exists — is what the
M6c move into ``operations.channels/acl/queue/presence`` must preserve.
No assertion depends on routing internals.

Policy streams live at ``<namespace>/<stream>``.  Per-channel HTTP routes
cannot address that slash form yet, so namespace-level routes carry the ACL
and deletion cases while channel meta uses a structural DM name.
"""

from __future__ import annotations

import http.client
import json
import urllib.parse

from conftest import http_create_namespace

PROJECT_ID = "team"
NAMESPACE = "project:team"
LOG = f"{NAMESPACE}/coordination"
QUEUE_CHANNEL = f"{NAMESPACE}/tasks"


def _req(
    url: str,
    method: str = "GET",
    token: str | None = None,
    body: dict | None = None,
) -> tuple[int, dict]:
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
        user: store.create_token(user_id=user, label=f"{user} parity token")["token"]
        for user in ("alice", "bob", "carol", "eve")
    }


def _supertoken(store) -> str:
    return store.create_token(user_id=None, label="parity supertoken")["token"]


def _project(url: str, token: str, name: str = PROJECT_ID, owner: str | None = None) -> None:
    status, data = http_create_namespace(url, token, template="project", name=name, owner=owner)
    assert status == 201, data


def _create(url: str, token: str, name: str, **extra) -> tuple[int, dict]:
    body = {"name": name, "type": "log", **extra}
    return _req(f"{url}/v1/channels", "POST", token, body)


def _publish(url: str, token: str, sender: str, channel: str, **extra) -> str:
    status, data = _req(
        f"{url}/v1/publish",
        "POST",
        token,
        {"channel": channel, "sender": sender, "msg_type": "chat", "payload": "parity", **extra},
    )
    assert status == 200, data
    return data["message_id"]


def _add_namespace_acl(url: str, token: str, namespace: str, user_id: str, permission: str) -> None:
    status, data = _req(
        f"{url}/v1/namespaces/{namespace}/acl",
        "POST",
        token,
        {"user_id": user_id, "permission": permission},
    )
    assert status == 200, data


def _namespace_acl(url: str, token: str, namespace: str) -> dict[str, dict]:
    status, data = _req(f"{url}/v1/namespaces/{namespace}/acl", "GET", token)
    assert status == 200, data
    return {entry["user_id"]: entry for entry in data["acl"]}


# ── Channels ────────────────────────────────────────────────────────────


def test_scoped_create_forces_the_token_user_as_owner(mansio_server) -> None:
    url, store, _bus, _server = mansio_server
    tok = _tokens(store)
    _project(url, tok["alice"])

    status, data = _create(url, tok["alice"], "project:team/ops", owner="bob")

    assert status == 201, data
    owner = data["channel"]["owner"]
    assert owner == "alice"
    assert owner not in ("", "admin")


def test_supertoken_create_requires_and_records_an_explicit_owner(mansio_server) -> None:
    url, store, _bus, _server = mansio_server
    supertoken = _supertoken(store)

    status, data = _create(url, supertoken, "project:team/ops")
    assert status == 400, data
    assert data == {
        "error": "Bad Request",
        "message": "'owner' is required for supertoken/no-auth",
    }

    status, data = _create(url, supertoken, "project:team/ops", owner="operator")
    assert status == 404, data
    assert data == {"error": "Not Found", "message": "Namespace 'project:team' not found"}

    _project(url, supertoken, owner="operator")
    status, data = _create(url, supertoken, "project:team/ops", owner="operator")
    assert status == 201, data
    assert data["channel"]["owner"] == "operator"


def test_private_listing_uses_the_read_rule_in_both_modes(mansio_server) -> None:
    url, store, _bus, _server = mansio_server
    tok = _tokens(store)
    supertoken = _supertoken(store)
    _project(url, tok["alice"])
    _publish(url, tok["alice"], "alice", LOG)
    _add_namespace_acl(url, tok["alice"], NAMESPACE, "bob", "viewer")

    def visible(token: str, detail: bool) -> set[str]:
        suffix = "?detail=true" if detail else ""
        status, data = _req(f"{url}/v1/channels{suffix}", "GET", token)
        assert status == 200, data
        return {ch["name"] if isinstance(ch, dict) else ch for ch in data["channels"]}

    for detail in (False, True):
        assert LOG not in visible(tok["eve"], detail), detail
        assert LOG in visible(tok["bob"], detail), detail
        assert LOG in visible(supertoken, detail), detail


def test_channel_meta_hides_a_private_channel_from_an_outsider(mansio_server) -> None:
    url, store, _bus, _server = mansio_server
    tok = _tokens(store)
    dm = "dm:alice:bob"
    _publish(url, tok["alice"], "alice", dm)

    status, denied = _req(f"{url}/v1/channels/{dm}/meta", "GET", tok["eve"])
    assert status == 404, denied
    assert denied == {"error": "Not Found", "message": f"Channel '{dm}' not found"}

    unknown_status, unknown = _req(f"{url}/v1/channels/missing-lane/meta", "GET", tok["eve"])
    assert unknown_status == 404
    assert unknown == {"error": "Not Found", "message": "Channel 'missing-lane' not found"}

    status, data = _req(f"{url}/v1/channels/{dm}/meta", "GET", tok["bob"])
    assert status == 200, data
    assert data["channel"]["name"] == dm
    assert data["channel"]["type"] == "log"


def test_delete_channel_is_owner_only(mansio_server) -> None:
    url, store, _bus, _server = mansio_server
    tok = _tokens(store)
    _project(url, tok["alice"])
    _publish(url, tok["alice"], "alice", LOG)

    status, data = _req(f"{url}/v1/namespaces/{NAMESPACE}", "DELETE", tok["bob"])
    assert status == 403, data
    assert data == {
        "error": "Forbidden",
        "message": "Agent 'bob' lacks manage permission on 'project:team'",
    }

    status, data = _req(f"{url}/v1/namespaces/{NAMESPACE}", "DELETE", tok["alice"])
    assert status == 200, data
    assert data == {"deleted": True, "namespace": NAMESPACE}


def test_delete_missing_channel_keeps_the_caller_specific_status(mansio_server) -> None:
    url, store, _bus, _server = mansio_server
    tok = _tokens(store)
    supertoken = _supertoken(store)

    status, data = _req(f"{url}/v1/namespaces/ghost-lane", "DELETE", tok["bob"])
    assert status == 404, data
    assert data == {"error": "Not Found", "message": "Namespace 'ghost-lane' not found"}

    status, data = _req(f"{url}/v1/namespaces/ghost-lane", "DELETE", supertoken)
    assert status == 404, data
    assert data == {"error": "Not Found", "message": "Namespace 'ghost-lane' not found"}


# ── ACL ─────────────────────────────────────────────────────────────────


def test_scoped_acl_writes_record_the_caller_as_grantor(mansio_server) -> None:
    url, store, _bus, _server = mansio_server
    tok = _tokens(store)
    _project(url, tok["alice"])

    _add_namespace_acl(url, tok["alice"], NAMESPACE, "bob", "viewer")
    assert _namespace_acl(url, tok["alice"], NAMESPACE)["bob"]["granted_by"] == "alice"

    _add_namespace_acl(url, tok["alice"], NAMESPACE, "carol", "member")
    carol = _namespace_acl(url, tok["alice"], NAMESPACE)["carol"]
    assert carol["granted_by"] == "alice"
    assert carol["permission"] == "member"


def test_supertoken_acl_writes_record_no_grantor(mansio_server) -> None:
    url, store, _bus, _server = mansio_server
    supertoken = _supertoken(store)
    _project(url, supertoken, owner="operator")

    _add_namespace_acl(url, supertoken, NAMESPACE, "bob", "viewer")
    assert _namespace_acl(url, supertoken, NAMESPACE)["bob"]["granted_by"] is None

    _add_namespace_acl(url, supertoken, NAMESPACE, "carol", "member")
    carol = _namespace_acl(url, supertoken, NAMESPACE)["carol"]
    assert carol["granted_by"] is None
    assert carol["permission"] == "member"


def test_acl_access_uses_the_manage_gate(mansio_server) -> None:
    url, store, _bus, _server = mansio_server
    tok = _tokens(store)
    _project(url, tok["alice"])
    _add_namespace_acl(url, tok["alice"], NAMESPACE, "bob", "viewer")

    add = {"user_id": "carol", "permission": "member"}
    status, data = _req(f"{url}/v1/namespaces/{NAMESPACE}/acl", "POST", tok["bob"], add)
    assert status == 403, data
    assert data == {
        "error": "Forbidden",
        "message": "Agent 'bob' lacks manage permission on 'project:team'",
    }

    status, data = _req(f"{url}/v1/namespaces/{NAMESPACE}/acl", "GET", tok["bob"])
    assert status == 200, data
    assert {entry["user_id"] for entry in data["acl"]} == {"alice", "bob"}

    status, data = _req(f"{url}/v1/namespaces/{NAMESPACE}/acl", "GET", tok["eve"])
    assert status == 404, data
    assert data == {"error": "Not Found", "message": "Namespace 'project:team' not found"}

    assert _namespace_acl(url, tok["alice"], NAMESPACE)["bob"]["permission"] == "viewer"


# ── Queue ───────────────────────────────────────────────────────────────


def test_scoped_claim_ignores_the_body_claimed_by(mansio_server) -> None:
    url, store, _bus, _server = mansio_server
    tok = _tokens(store)
    _project(url, tok["alice"])
    _publish(url, tok["alice"], "alice", QUEUE_CHANNEL, queue=True)

    status, data = _req(
        f"{url}/v1/queue/claim",
        "POST",
        tok["alice"],
        {"channel": QUEUE_CHANNEL, "claimed_by": "bob"},
    )

    assert status == 200, data
    assert data["claimed"] is True
    assert data["result"]["claimed_by"] == "alice"


def test_supertoken_claim_requires_and_records_the_explicit_claimer(mansio_server) -> None:
    url, store, _bus, _server = mansio_server
    tok = _tokens(store)
    supertoken = _supertoken(store)
    _project(url, tok["alice"])
    _publish(url, tok["alice"], "alice", QUEUE_CHANNEL, queue=True)

    status, data = _req(
        f"{url}/v1/queue/claim",
        "POST",
        supertoken,
        {"channel": QUEUE_CHANNEL},
    )
    assert status == 400, data
    assert data == {"error": "Bad Request", "message": "Missing 'claimed_by'"}

    status, data = _req(
        f"{url}/v1/queue/claim",
        "POST",
        supertoken,
        {"channel": QUEUE_CHANNEL, "claimed_by": "dispatcher"},
    )
    assert status == 200, data
    assert data["claimed"] is True
    assert data["result"]["claimed_by"] == "dispatcher"


def test_queue_status_denial_is_the_no_state_body(mansio_server) -> None:
    url, store, _bus, _server = mansio_server
    tok = _tokens(store)
    _project(url, tok["alice"])
    message_id = _publish(url, tok["alice"], "alice", QUEUE_CHANNEL, queue=True)

    # The state exists and is visible to a participant.
    status, data = _req(f"{url}/v1/queue/status?message_id={message_id}", "GET", tok["alice"])
    assert status == 200, data
    assert data["found"] is True

    status, denied = _req(f"{url}/v1/queue/status?message_id={message_id}", "GET", tok["eve"])
    assert status == 404, denied

    status, absent = _req(f"{url}/v1/queue/status?message_id=no-such-message", "GET", tok["eve"])
    assert status == 404, absent

    assert denied == absent
    assert denied == {"error": "Not Found", "message": "No queue status for this message"}


# ── Presence ────────────────────────────────────────────────────────────


def test_heartbeat_for_self_succeeds(mansio_server) -> None:
    url, store, _bus, _server = mansio_server
    tok = _tokens(store)

    status, data = _req(f"{url}/v1/presence/heartbeat", "POST", tok["alice"], {"user_id": "alice"})

    assert status == 200, data
    assert data == {"ok": True}


def test_scoped_heartbeat_as_another_user_is_forbidden(mansio_server) -> None:
    url, store, _bus, _server = mansio_server
    tok = _tokens(store)

    status, data = _req(f"{url}/v1/presence/heartbeat", "POST", tok["alice"], {"user_id": "bob"})

    assert status == 403, data
    assert data == {
        "error": "Forbidden",
        "message": "Token bound to 'alice', cannot heartbeat as 'bob'",
    }


def test_supertoken_may_heartbeat_as_anyone(mansio_server) -> None:
    url, store, _bus, _server = mansio_server
    supertoken = _supertoken(store)

    status, data = _req(f"{url}/v1/presence/heartbeat", "POST", supertoken, {"user_id": "agent-z"})

    assert status == 200, data
    assert data == {"ok": True}
