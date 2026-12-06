"""Tests for input validation in publish, query, and presence endpoints.

Covers:
- Malformed/empty JSON body → 400, not 500 (issue #66)
- msg_type validation: empty, whitespace, over-length (issue #67)
- Non-string payload rejection: int, bool, dict, list (issue #73)
- Empty/whitespace payload rejection (issue #51)
- Negative/zero limit rejection (issue #52)
- Presence endpoint timeout validation (issue #221)
"""

from __future__ import annotations

import pytest
from conftest import http_create_channel, http_create_namespace
from mansio._vendor.httpclient import Client as HttpClient
from mansio_client import MansioClient
from mansio_client.transport import MansioAPIError

_NS = "validation"
_STREAMS = (
    "project:validation/test-msgtype",
    "project:validation/test-paytype",
    "project:validation/test-paytype-ok",
    "project:validation/test-lim",
    "project:validation/test-size",
    "project:validation/test-meta",
    "project:validation/general",
)


@pytest.fixture(autouse=True)
def _validation_streams(server_url):
    """Provision the namespaced policy streams these HTTP tests publish to."""
    status, _ = http_create_namespace(server_url, name=_NS, owner="tester")
    assert status == 201
    for channel in _STREAMS:
        status, _ = http_create_channel(server_url, channel, owner="tester")
        assert status == 201
    return server_url


class TestMalformedBody:
    """Malformed or empty JSON body should return 400, not 500."""

    def test_empty_body(self, server_url: str) -> None:
        http = HttpClient()
        resp = http.post(
            f"{server_url}/v1/publish",
            data=b"",
            headers={"Content-Type": "application/json"},
        )
        assert resp.status_code == 400, f"empty body: expected 400, got {resp.status_code}"
        http.close()

    def test_invalid_json(self, server_url: str) -> None:
        http = HttpClient()
        resp = http.post(
            f"{server_url}/v1/publish",
            data=b"not json at all",
            headers={"Content-Type": "application/json"},
        )
        assert resp.status_code == 400, f"invalid json: expected 400, got {resp.status_code}"
        http.close()

    def test_null_body(self, server_url: str) -> None:
        http = HttpClient()
        resp = http.post(
            f"{server_url}/v1/publish",
            data=b"null",
            headers={"Content-Type": "application/json"},
        )
        assert resp.status_code == 400, f"null body: expected 400, got {resp.status_code}"
        http.close()

    def test_array_body(self, server_url: str) -> None:
        http = HttpClient()
        resp = http.post(
            f"{server_url}/v1/publish",
            json=[1, 2, 3],
        )
        assert resp.status_code == 400, f"array body: expected 400, got {resp.status_code}"
        http.close()


class TestMsgTypeValidation:
    """msg_type must be a non-empty string, max 64 chars."""

    def _publish(self, http, url, msg_type):
        return http.post(
            f"{url}/v1/publish",
            json={
                "channel": "project:validation/test-msgtype",
                "sender": "tester",
                "msg_type": msg_type,
                "payload": "test payload",
            },
        )

    def test_valid_msg_types(self, server_url: str) -> None:
        http = HttpClient()
        for mtype in ["chat", "note", "thought", "custom-type"]:
            resp = self._publish(http, server_url, mtype)
            assert resp.status_code == 200, f"msg_type={mtype!r}: expected 200"
        http.close()

    def test_empty_msg_type_rejected(self, server_url: str) -> None:
        http = HttpClient()
        resp = self._publish(http, server_url, "")
        assert resp.status_code == 400
        http.close()

    def test_whitespace_msg_type_rejected(self, server_url: str) -> None:
        http = HttpClient()
        resp = self._publish(http, server_url, "   ")
        assert resp.status_code == 400
        http.close()

    def test_overlength_msg_type_rejected(self, server_url: str) -> None:
        http = HttpClient()
        resp = self._publish(http, server_url, "a" * 65)
        assert resp.status_code == 400
        http.close()

    def test_64_char_msg_type_accepted(self, server_url: str) -> None:
        http = HttpClient()
        resp = self._publish(http, server_url, "a" * 64)
        assert resp.status_code == 200
        http.close()


class TestPayloadTypeValidation:
    """Non-string payloads must be rejected with 400, not 500."""

    def _publish(self, http, url, payload):
        return http.post(
            f"{url}/v1/publish",
            json={
                "channel": "project:validation/test-paytype",
                "sender": "tester",
                "msg_type": "chat",
                "payload": payload,
            },
        )

    def test_int_payload_rejected(self, server_url: str) -> None:
        http = HttpClient()
        resp = self._publish(http, server_url, 42)
        assert resp.status_code == 400, f"int payload: expected 400, got {resp.status_code}"
        http.close()

    def test_bool_payload_rejected(self, server_url: str) -> None:
        http = HttpClient()
        resp = self._publish(http, server_url, True)
        assert resp.status_code == 400, f"bool payload: expected 400, got {resp.status_code}"
        http.close()

    def test_dict_payload_rejected(self, server_url: str) -> None:
        http = HttpClient()
        resp = self._publish(http, server_url, {"key": "val"})
        assert resp.status_code == 400, f"dict payload: expected 400, got {resp.status_code}"
        http.close()

    def test_list_payload_rejected(self, server_url: str) -> None:
        http = HttpClient()
        resp = self._publish(http, server_url, [1, 2, 3])
        assert resp.status_code == 400, f"list payload: expected 400, got {resp.status_code}"
        http.close()

    def test_empty_string_rejected(self, server_url: str) -> None:
        client = MansioClient(server_url, "tester")
        with pytest.raises(MansioAPIError) as exc_info:
            client.channel_send("project:validation/test-paytype", "")
        assert exc_info.value.status_code == 400
        client.close()

    def test_whitespace_string_rejected(self, server_url: str) -> None:
        client = MansioClient(server_url, "tester")
        with pytest.raises(MansioAPIError) as exc_info:
            client.channel_send("project:validation/test-paytype", "   \t\n  ")
        assert exc_info.value.status_code == 400
        client.close()

    def test_valid_string_accepted(self, server_url: str) -> None:
        client = MansioClient(server_url, "tester")
        client.channel_send("project:validation/test-paytype-ok", "hello world")
        msgs = client.channel_read("project:validation/test-paytype-ok")
        assert len(msgs) == 1
        assert msgs[0].payload == "hello world"
        client.close()


class TestLimitValidation:
    """Limit parameter validation in query endpoint."""

    def test_negative_limit_rejected(self, server_url: str) -> None:
        http = HttpClient()
        resp = http.get(f"{server_url}/v1/query?channel=project:validation/test-lim&limit=-1")
        assert resp.status_code == 400
        http.close()

    def test_zero_limit_rejected(self, server_url: str) -> None:
        http = HttpClient()
        resp = http.get(f"{server_url}/v1/query?channel=project:validation/test-lim&limit=0")
        assert resp.status_code == 400
        http.close()

    def test_positive_limit_accepted(self, server_url: str) -> None:
        client = MansioClient(server_url, "tester")
        client.channel_send("project:validation/test-lim", "msg1")
        client.channel_send("project:validation/test-lim", "msg2")
        msgs = client.channel_read("project:validation/test-lim", limit=1)
        assert len(msgs) == 1
        client.close()

    def test_float_limit_rejected(self, server_url: str) -> None:
        http = HttpClient()
        resp = http.get(f"{server_url}/v1/query?channel=project:validation/test-lim&limit=3.5")
        assert resp.status_code == 400
        http.close()


class TestPayloadSizeLimit:
    """Payload must not exceed 256 KB (issue #58)."""

    def test_large_payload_rejected(self, server_url: str) -> None:
        http = HttpClient()
        oversized = "a" * (256 * 1024 + 1)  # 256 KB + 1 byte
        resp = http.post(
            f"{server_url}/v1/publish",
            json={
                "channel": "project:validation/test-size",
                "sender": "tester",
                "msg_type": "text",
                "payload": oversized,
            },
        )
        assert resp.status_code == 400, f"oversized payload: expected 400, got {resp.status_code}"
        http.close()

    def test_max_payload_accepted(self, server_url: str) -> None:
        http = HttpClient()
        exact = "a" * (256 * 1024)  # exactly 256 KB
        resp = http.post(
            f"{server_url}/v1/publish",
            json={
                "channel": "project:validation/test-size",
                "sender": "tester",
                "msg_type": "text",
                "payload": exact,
            },
        )
        assert resp.status_code == 200, f"exact 256KB payload: expected 200, got {resp.status_code}"
        http.close()

    def test_normal_payload_accepted(self, server_url: str) -> None:
        http = HttpClient()
        resp = http.post(
            f"{server_url}/v1/publish",
            json={
                "channel": "project:validation/test-size",
                "sender": "tester",
                "msg_type": "text",
                "payload": "hello world",
            },
        )
        assert resp.status_code == 200, f"normal payload: expected 200, got {resp.status_code}"
        http.close()


class TestMetadataValidation:
    """metadata must be a JSON object (dict) or null/absent."""

    def _publish(self, http, url, **extra):
        body = {
            "channel": "project:validation/test-meta",
            "sender": "tester",
            "msg_type": "chat",
            "payload": "hello",
        }
        body.update(extra)
        return http.post(f"{url}/v1/publish", json=body)

    def test_string_metadata_rejected(self, server_url: str) -> None:
        http = HttpClient()
        resp = self._publish(http, server_url, metadata="not-a-dict")
        assert resp.status_code == 400, f"string metadata: expected 400, got {resp.status_code}"
        http.close()

    def test_list_metadata_rejected(self, server_url: str) -> None:
        http = HttpClient()
        resp = self._publish(http, server_url, metadata=[1, 2, 3])
        assert resp.status_code == 400, f"list metadata: expected 400, got {resp.status_code}"
        http.close()

    def test_int_metadata_rejected(self, server_url: str) -> None:
        http = HttpClient()
        resp = self._publish(http, server_url, metadata=42)
        assert resp.status_code == 400, f"int metadata: expected 400, got {resp.status_code}"
        http.close()

    def test_bool_metadata_rejected(self, server_url: str) -> None:
        http = HttpClient()
        resp = self._publish(http, server_url, metadata=True)
        assert resp.status_code == 400, f"bool metadata: expected 400, got {resp.status_code}"
        http.close()

    def test_dict_metadata_accepted(self, server_url: str) -> None:
        http = HttpClient()
        resp = self._publish(http, server_url, metadata={"key": "val"})
        assert resp.status_code == 200, f"dict metadata: expected 200, got {resp.status_code}"
        http.close()

    def test_null_metadata_accepted(self, server_url: str) -> None:
        http = HttpClient()
        resp = self._publish(http, server_url, metadata=None)
        assert resp.status_code == 200, f"null metadata: expected 200, got {resp.status_code}"
        # Also test omitted metadata
        resp2 = self._publish(http, server_url)
        assert resp2.status_code == 200, f"omitted metadata: expected 200, got {resp2.status_code}"
        http.close()


class TestPresenceTimeoutValidation:
    """Malformed timeout on presence endpoints should return 400 (#221)."""

    @pytest.mark.parametrize(
        "timeout_val",
        ["notanumber", "abc", "3.5", "null"],
        ids=["word", "alpha", "float", "null-string"],
    )
    def test_presence_list_bad_timeout(self, server_url: str, timeout_val: str) -> None:
        http = HttpClient()
        resp = http.get(f"{server_url}/v1/presence?timeout={timeout_val}")
        assert resp.status_code == 400, (
            f"GET /v1/presence?timeout={timeout_val!r}: expected 400, got {resp.status_code}"
        )
        http.close()

    def test_presence_list_negative_timeout(self, server_url: str) -> None:
        http = HttpClient()
        resp = http.get(f"{server_url}/v1/presence?timeout=-1")
        assert resp.status_code == 400, "GET /v1/presence?timeout=-1: expected 400, got " + str(
            resp.status_code
        )
        http.close()

    def test_presence_list_zero_timeout(self, server_url: str) -> None:
        http = HttpClient()
        resp = http.get(f"{server_url}/v1/presence?timeout=0")
        assert resp.status_code == 400, "GET /v1/presence?timeout=0: expected 400, got " + str(
            resp.status_code
        )
        http.close()

    @pytest.mark.parametrize(
        "timeout_val",
        ["notanumber", "abc", "3.5", "null"],
        ids=["word", "alpha", "float", "null-string"],
    )
    def test_presence_agent_bad_timeout(self, server_url: str, timeout_val: str) -> None:
        http = HttpClient()
        resp = http.get(f"{server_url}/v1/presence/some-agent?timeout={timeout_val}")
        assert resp.status_code == 400, (
            f"GET /v1/presence/<user_id>?timeout={timeout_val!r}: "
            f"expected 400, got {resp.status_code}"
        )
        http.close()

    def test_presence_agent_negative_timeout(self, server_url: str) -> None:
        http = HttpClient()
        resp = http.get(f"{server_url}/v1/presence/some-agent?timeout=-1")
        assert resp.status_code == 400, (
            "GET /v1/presence/<user_id>?timeout=-1: expected 400, got " + str(resp.status_code)
        )
        http.close()

    def test_presence_valid_timeout(self, server_url: str) -> None:
        http = HttpClient()
        resp = http.get(f"{server_url}/v1/presence?timeout=60")
        assert resp.status_code == 200, "GET /v1/presence?timeout=60: expected 200, got " + str(
            resp.status_code
        )
        http.close()


class TestPublishSenderAndReferences:
    """The publish contract requires a sender and string-or-null references."""

    def _publish(self, server_url: str, **overrides):
        body = {
            "channel": "project:validation/general",
            "sender": "agent-x",
            "msg_type": "text",
            "payload": "hi",
        }
        body.update(overrides)
        http = HttpClient()
        try:
            return http.post(f"{server_url}/v1/publish", json=body)
        finally:
            http.close()

    def test_whitespace_sender_rejected(self, server_url: str) -> None:
        resp = self._publish(server_url, sender="   ")
        assert resp.status_code == 400, resp.text
        assert resp.json()["message"] == "Sender must be a non-empty string"

    def test_non_string_intent_rejected(self, server_url: str) -> None:
        resp = self._publish(server_url, intent=123)
        assert resp.status_code == 400, resp.text
        assert resp.json()["message"] == "'intent' must be a string or null"

    def test_non_string_parent_id_rejected(self, server_url: str) -> None:
        resp = self._publish(server_url, parent_id=123)
        assert resp.status_code == 400, resp.text
        assert resp.json()["message"] == "'parent_id' must be a string or null"

    def test_null_references_accepted(self, server_url: str) -> None:
        resp = self._publish(server_url, parent_id=None, intent=None)
        assert resp.status_code == 200, resp.text
