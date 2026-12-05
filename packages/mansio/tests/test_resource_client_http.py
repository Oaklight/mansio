"""Live HTTP tests for the client-side resource envelope helper.

The unit matrix lives in ``packages/mansio-client/tests/test_resource_client.py``;
these tests prove the server accepts the envelopes the helper builds and
rejects the same edge cases when a caller bypasses the builder.
"""

from __future__ import annotations

import pytest
from mansio_client import MansioAPIError, MansioClient, build_request, build_result
from mansio_client.resource import RESOURCE_JSON_MAX_BYTES

_REQUEST_ID = "01a00000-0000-7000-8000-000000000000"
_HUB_REPLY = "dm:hub-1:requester-1:requester-sess"


def _client(
    url: str,
    token_store,
    user_id: str,
    session_id: str | None = None,
    *,
    supertoken: bool = False,
) -> MansioClient:
    token = token_store.create_token(
        user_id=None if supertoken else user_id, label=f"{user_id} test token"
    )["token"]
    return MansioClient(
        url,
        user_id,
        token=token,
        session_id=session_id,
        derive_session_id=False,
    )


def _request_metadata(**overrides) -> dict:
    values = {
        "job_id": "job-1",
        "requester": "requester-1",
        "resource": "tool",
        "reply_to": _HUB_REPLY,
        "params": {},
    }
    values.update(overrides)
    return build_request(**values)


def _result_metadata(**overrides) -> dict:
    values = {
        "job_id": "job-1",
        "requester": "requester-1",
        "resource": "tool",
        "request_msg_id": _REQUEST_ID,
        "status": "succeeded",
        "result": {"ok": True},
        "sender": "hub-1",
        "reply_to": _HUB_REPLY,
    }
    values.update(overrides)
    return build_result(**values)


def _rejected(client: MansioClient, metadata: dict, fragment: str, status_code: int = 400) -> None:
    with pytest.raises(MansioAPIError) as exc:
        client.channel_send("jobs", "bad envelope", msg_type="resource", metadata=metadata)
    assert exc.value.status_code == status_code
    assert fragment in str(exc.value)


class TestResourceClientAccepted:
    def test_built_request_and_terminal_result_are_accepted(self, mansio_server) -> None:
        url, token_store, _bus, _server = mansio_server
        requester = _client(url, token_store, "requester-1", "requester-sess")
        hub = _client(url, token_store, "hub-1", "hub-sess", supertoken=True)

        request_id = requester.resource_request(
            "jobs", job_id="job-1", resource="tool", hub="hub-1", params={"x": 1}
        )
        manager = hub.resource_manager()
        result = manager.build_result(
            job_id="job-1",
            requester="requester-1",
            resource="tool",
            request_msg_id=request_id,
            status="succeeded",
            result={"ok": True},
            reply_to=_HUB_REPLY,
        )

        assert manager.publish_terminal(result) is not None
        assert manager.publish_terminal(result) is None

        messages = requester.channel_read(_HUB_REPLY, limit=10)
        assert [message.payload for message in messages] == ["resource result succeeded"]

    def test_built_dm_request_is_accepted(self, mansio_server) -> None:
        url, token_store, _bus, _server = mansio_server
        requester = _client(url, token_store, "requester-1", "requester-sess")

        message_id = requester.resource_request_dm(
            "hub-1", job_id="job-2", resource="board", params={"y": 2}
        )

        assert message_id

    def test_params_ref_request_is_accepted(self, mansio_server) -> None:
        url, token_store, _bus, _server = mansio_server
        requester = _client(url, token_store, "requester-1", "requester-sess")

        message_id = requester.resource_request(
            "jobs",
            job_id="job-3",
            resource="hpc",
            hub="hub-1",
            params_ref="artifact:params",
        )

        assert message_id

    def test_128_char_job_id_is_accepted(self, mansio_server) -> None:
        url, token_store, _bus, _server = mansio_server
        requester = _client(url, token_store, "requester-1", "requester-sess")

        message_id = requester.resource_request(
            "jobs", job_id="A" * 128, resource="tool", hub="hub-1", params={}
        )

        assert message_id

    def test_terminal_result_without_reply_to_uses_fallback_channel(self, mansio_server) -> None:
        url, token_store, _bus, _server = mansio_server
        hub = _client(url, token_store, "hub-1", "hub-sess", supertoken=True)
        manager = hub.resource_manager()
        result = manager.build_result(
            job_id="job-4",
            requester="requester-1",
            resource="tool",
            request_msg_id=_REQUEST_ID,
            status="failed",
            error="worker crashed",
        )

        assert manager.publish_terminal(result, channel="jobs") is not None


class TestResourceClientRejected:
    def test_request_resource_enum(self, mansio_server) -> None:
        url, token_store, _bus, _server = mansio_server
        requester = _client(url, token_store, "requester-1", "requester-sess")
        metadata = _request_metadata()
        metadata["resource"] = "gpu"

        _rejected(requester, metadata, "metadata.resource")

    def test_request_reply_to_participant(self, mansio_server) -> None:
        url, token_store, _bus, _server = mansio_server
        requester = _client(url, token_store, "requester-1", "requester-sess")
        metadata = _request_metadata()
        metadata["reply_to"] = "dm:hub-1:other-1:requester-sess"

        _rejected(requester, metadata, "must target the sender")

    def test_request_params_xor(self, mansio_server) -> None:
        url, token_store, _bus, _server = mansio_server
        requester = _client(url, token_store, "requester-1", "requester-sess")
        metadata = _request_metadata()
        metadata["params_ref"] = "artifact:params"

        _rejected(requester, metadata, "exactly one of")

    def test_request_params_cap(self, mansio_server) -> None:
        url, token_store, _bus, _server = mansio_server
        requester = _client(url, token_store, "requester-1", "requester-sess")
        metadata = _request_metadata()
        metadata["params"] = {"data": "x" * RESOURCE_JSON_MAX_BYTES}

        _rejected(requester, metadata, str(RESOURCE_JSON_MAX_BYTES))

    def test_request_job_id_grammar(self, mansio_server) -> None:
        url, token_store, _bus, _server = mansio_server
        requester = _client(url, token_store, "requester-1", "requester-sess")
        metadata = _request_metadata()
        metadata["job_id"] = "job/1"

        _rejected(requester, metadata, "metadata.job_id")

    def test_result_job_id_grammar(self, mansio_server) -> None:
        url, token_store, _bus, _server = mansio_server
        hub = _client(url, token_store, "hub-1", "hub-sess", supertoken=True)
        metadata = _result_metadata()
        metadata["job_id"] = "x" * 129

        _rejected(hub, metadata, "metadata.job_id")

    def test_job_id_trailing_newline_is_rejected(self, mansio_server) -> None:
        url, token_store, _bus, _server = mansio_server
        requester = _client(url, token_store, "requester-1", "requester-sess")
        metadata = _request_metadata()
        metadata["job_id"] = "A" * 128 + "\n"

        _rejected(requester, metadata, "metadata.job_id")

    def test_request_msg_id_trailing_newline_is_rejected(self, mansio_server) -> None:
        url, token_store, _bus, _server = mansio_server
        hub = _client(url, token_store, "hub-1", "hub-sess", supertoken=True)
        metadata = _result_metadata()
        metadata["request_msg_id"] = _REQUEST_ID + "\n"

        _rejected(hub, metadata, "metadata.request_msg_id")

    def test_total_metadata_cap(self, mansio_server) -> None:
        url, token_store, _bus, _server = mansio_server
        hub = _client(url, token_store, "hub-1", "hub-sess", supertoken=True)
        metadata = _result_metadata(status="failed")
        metadata.pop("result")
        metadata["result"] = {"data": "x" * (RESOURCE_JSON_MAX_BYTES - 30)}
        metadata["error"] = "e" * RESOURCE_JSON_MAX_BYTES

        _rejected(hub, metadata, "Metadata exceeds")

    def test_user_requester_identity_is_forbidden(self, mansio_server) -> None:
        url, token_store, _bus, _server = mansio_server
        requester = _client(url, token_store, "requester-1", "requester-sess")
        metadata = _request_metadata()
        metadata["requester"] = "other-1"

        _rejected(requester, metadata, "cannot set requester", status_code=403)

    def test_result_request_msg_id_shape(self, mansio_server) -> None:
        url, token_store, _bus, _server = mansio_server
        hub = _client(url, token_store, "hub-1", "hub-sess", supertoken=True)
        metadata = _result_metadata()
        metadata["request_msg_id"] = "msg-1"

        _rejected(hub, metadata, "metadata.request_msg_id")

    def test_result_attempt_pairing(self, mansio_server) -> None:
        url, token_store, _bus, _server = mansio_server
        hub = _client(url, token_store, "hub-1", "hub-sess", supertoken=True)
        metadata = _result_metadata(attempt=1, manager_job_id="mjob-1")
        metadata.pop("manager_job_id")

        _rejected(hub, metadata, "must be present together")

    def test_result_running_requires_attempt(self, mansio_server) -> None:
        url, token_store, _bus, _server = mansio_server
        hub = _client(url, token_store, "hub-1", "hub-sess", supertoken=True)
        metadata = _result_metadata(
            status="running",
            result=None,
            progress_done=1,
            attempt=1,
            manager_job_id="mjob-1",
        )
        metadata.pop("attempt")
        metadata.pop("manager_job_id")

        _rejected(hub, metadata, "metadata.status='running'")

    def test_result_hpc_requires_attempt(self, mansio_server) -> None:
        url, token_store, _bus, _server = mansio_server
        hub = _client(url, token_store, "hub-1", "hub-sess", supertoken=True)
        metadata = _result_metadata(resource="hpc", attempt=1, manager_job_id="mjob-1")
        metadata.pop("attempt")
        metadata.pop("manager_job_id")

        _rejected(hub, metadata, "resource='hpc'")

    def test_result_error_only_on_failed(self, mansio_server) -> None:
        url, token_store, _bus, _server = mansio_server
        hub = _client(url, token_store, "hub-1", "hub-sess", supertoken=True)
        metadata = _result_metadata()
        metadata["error"] = "boom"

        _rejected(hub, metadata, "metadata.error")

    def test_result_progress_only_on_running(self, mansio_server) -> None:
        url, token_store, _bus, _server = mansio_server
        hub = _client(url, token_store, "hub-1", "hub-sess", supertoken=True)
        metadata = _result_metadata()
        metadata["progress_done"] = 1

        _rejected(hub, metadata, "progress")

    def test_result_must_be_an_object(self, mansio_server) -> None:
        url, token_store, _bus, _server = mansio_server
        hub = _client(url, token_store, "hub-1", "hub-sess", supertoken=True)
        metadata = _result_metadata()
        metadata["result"] = "text"

        _rejected(hub, metadata, "metadata.result")

    def test_result_reply_to_echo_participants(self, mansio_server) -> None:
        url, token_store, _bus, _server = mansio_server
        hub = _client(url, token_store, "hub-1", "hub-sess", supertoken=True)
        metadata = _result_metadata()
        metadata["reply_to"] = "dm:hub-1:other-1:requester-sess"

        _rejected(hub, metadata, "hub-to-requester")
