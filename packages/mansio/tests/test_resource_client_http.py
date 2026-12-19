"""Live HTTP tests for the client-side resource envelope helper.

The unit matrix lives in ``packages/mansio-client/tests/test_resource_client.py``;
these tests prove the server accepts the envelopes the helper builds and
rejects the same edge cases when a caller bypasses the builder.
"""

from __future__ import annotations

import threading
import time

import pytest
from conftest import create_project_namespace
from mansio_client import MansioAPIError, MansioClient, build_request, build_result
from mansio_client.resource import RESOURCE_JSON_MAX_BYTES, ResourceWaitTimeout

_REQUEST_ID = "01a00000-0000-7000-8000-000000000000"
_HUB_REPLY = "dm:hub-1:requester-1:requester-sess"
_JOBS = "project:resource/jobs"


@pytest.fixture(autouse=True)
def _resource_stream(mansio_server):
    """Provision the namespaced channel this module publishes to."""
    _url, _store, bus, _server = mansio_server
    create_project_namespace(bus, "resource", owner="requester-1")
    bus.create_channel(
        _JOBS,
        "requester-1",
        visibility="public",
        namespace="project:resource",
    )
    return mansio_server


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
        client.channel_send(_JOBS, "bad envelope", msg_type="resource", metadata=metadata)
    assert exc.value.status_code == status_code
    assert fragment in str(exc.value)


def _find_request(
    client: MansioClient,
    job_id: str,
    *,
    channel: str = _JOBS,
    directed: bool = False,
    timeout: float = 5.0,
):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        messages = (
            client.dm_read("requester-1", limit=50, directed=True)
            if directed
            else client.channel_read(channel, limit=50, order="oldest")
        )
        for message in messages:
            metadata = message.metadata or {}
            if metadata.get("kind") == "resource.request" and metadata.get("job_id") == job_id:
                return message
        time.sleep(0.02)
    raise AssertionError(f"resource request {job_id!r} did not arrive")


def _start_responder(
    client: MansioClient,
    job_id: str,
    *,
    channel: str = _JOBS,
    directed: bool = False,
    resource: str = "tool",
) -> tuple[threading.Thread, list[BaseException]]:
    errors: list[BaseException] = []

    def respond() -> None:
        try:
            request = _find_request(client, job_id, channel=channel, directed=directed)
            manager = client.resource_manager()
            metadata = manager.build_result(
                job_id=job_id,
                requester="requester-1",
                resource=resource,
                request_msg_id=request.id,
                status="succeeded",
                result={"ok": True},
                reply_to=_HUB_REPLY,
            )
            assert manager.publish_terminal(metadata) is not None
        except BaseException as exc:  # pragma: no cover - surfaced by the test
            errors.append(exc)

    thread = threading.Thread(target=respond, daemon=True)
    thread.start()
    return thread, errors


class TestResourceClientAccepted:
    def test_built_request_and_terminal_result_are_accepted(self, mansio_server) -> None:
        url, token_store, _bus, _server = mansio_server
        requester = _client(url, token_store, "requester-1", "requester-sess")
        hub = _client(url, token_store, "hub-1", "hub-sess", supertoken=True)

        request_id = requester.resource_request(
            _JOBS, job_id="job-1", resource="tool", hub="hub-1", params={"x": 1}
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
            _JOBS,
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
            _JOBS, job_id="A" * 128, resource="tool", hub="hub-1", params={}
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

        assert manager.publish_terminal(result, channel=_JOBS) is not None


class TestResourceRequestAndWait:
    def test_channel_request_waits_without_consuming_unrelated_messages(
        self, mansio_server
    ) -> None:
        url, token_store, _bus, _server = mansio_server
        requester = _client(url, token_store, "requester-1", "requester-sess")
        hub = _client(url, token_store, "hub-1", "hub-sess", supertoken=True)
        hub.channel_send(_HUB_REPLY, "unrelated message")

        thread, errors = _start_responder(hub, "wait-1")
        result = requester.resource_request_and_wait(
            _JOBS,
            job_id="wait-1",
            resource="tool",
            hub="hub-1",
            params={"x": 1},
            expected_sender="hub-1",
            timeout=5,
            poll_interval=0.02,
        )
        thread.join(5)

        assert not thread.is_alive()
        assert errors == []
        assert result["kind"] == "resource.result"
        assert result["request_msg_id"]
        assert result["result"] == {"ok": True}

        polled = requester.channel_poll(_HUB_REPLY)
        assert [message.payload for message in polled] == [
            "unrelated message",
            "resource result succeeded",
        ]

    def test_request_and_wait_sees_a_result_published_before_waiting(
        self, mansio_server, monkeypatch
    ) -> None:
        url, token_store, _bus, _server = mansio_server
        requester = _client(url, token_store, "requester-1", "requester-sess")
        hub = _client(url, token_store, "hub-1", "hub-sess", supertoken=True)
        original_send = requester.channel_send

        def send_and_respond(channel, body, *, msg_type, metadata):
            request_id = original_send(channel, body, msg_type=msg_type, metadata=metadata)
            result = hub.resource_manager().build_result(
                job_id="race-1",
                requester="requester-1",
                resource="tool",
                request_msg_id=request_id,
                status="succeeded",
                result={"ok": True},
                reply_to=_HUB_REPLY,
            )
            hub.resource_manager().publish(result)
            return request_id

        monkeypatch.setattr(requester, "channel_send", send_and_respond)
        result = requester.resource_request_and_wait(
            _JOBS,
            job_id="race-1",
            resource="tool",
            hub="hub-1",
            params={},
            expected_sender="hub-1",
            timeout=5,
            poll_interval=0.02,
        )

        assert result["result"] == {"ok": True}

    def test_job_id_mismatch_is_ignored(self, mansio_server) -> None:
        url, token_store, _bus, _server = mansio_server
        requester = _client(url, token_store, "requester-1", "requester-sess")
        hub = _client(url, token_store, "hub-1", "hub-sess", supertoken=True)
        manager = hub.resource_manager()
        request_id = requester.resource_request(
            _JOBS, job_id="job-1", resource="tool", hub="hub-1", params={}
        )
        wrong = manager.build_result(
            job_id="other-job",
            requester="requester-1",
            resource="tool",
            request_msg_id=request_id,
            status="succeeded",
            result={"ok": False},
            reply_to=_HUB_REPLY,
        )
        matching = manager.build_result(
            job_id="job-1",
            requester="requester-1",
            resource="tool",
            request_msg_id=request_id,
            status="succeeded",
            result={"ok": True},
            reply_to=_HUB_REPLY,
        )
        manager.publish(wrong)
        manager.publish(matching)

        result = requester.resource_manager().wait_for_result(
            request_id,
            reply_channel=_HUB_REPLY,
            job_id="job-1",
            timeout=0,
        )

        assert result == matching

    def test_terminal_result_for_another_requester_session_is_ignored(self, mansio_server) -> None:
        url, token_store, _bus, _server = mansio_server
        requester = _client(url, token_store, "requester-1", "requester-sess")
        other_session = _client(url, token_store, "requester-1", "other-sess")
        hub = _client(url, token_store, "hub-1", "hub-sess", supertoken=True)
        manager = hub.resource_manager()
        request_id = requester.resource_request(
            _JOBS, job_id="wrong-session", resource="tool", hub="hub-1", params={}
        )
        wrong_reply = "dm:hub-1:requester-1:other-sess"
        wrong = manager.build_result(
            job_id="wrong-session",
            requester="requester-1",
            resource="tool",
            request_msg_id=request_id,
            status="succeeded",
            result={"ok": False},
            reply_to=wrong_reply,
        )
        matching = manager.build_result(
            job_id="wrong-session",
            requester="requester-1",
            resource="tool",
            request_msg_id=request_id,
            status="succeeded",
            result={"ok": True},
            reply_to=_HUB_REPLY,
        )
        manager.publish(wrong)
        assert [message.payload for message in other_session.channel_read(wrong_reply)] == [
            "resource result succeeded"
        ]
        manager.publish(matching)

        result = requester.resource_manager().wait_for_result(
            request_id,
            reply_channel=_HUB_REPLY,
            timeout=0,
        )

        assert result == matching

    def test_request_and_wait_times_out(self, mansio_server) -> None:
        url, token_store, _bus, _server = mansio_server
        requester = _client(url, token_store, "requester-1", "requester-sess")

        with pytest.raises(ResourceWaitTimeout) as exc:
            requester.resource_request_and_wait(
                _JOBS,
                job_id="wait-timeout",
                resource="tool",
                hub="hub-1",
                params={},
                timeout=0.1,
                poll_interval=0.01,
            )

        assert exc.value.requester == "requester-1"
        assert exc.value.job_id == "wait-timeout"

    def test_directed_dm_request_waits_for_the_dm_reply(self, mansio_server) -> None:
        url, token_store, _bus, _server = mansio_server
        requester = _client(url, token_store, "requester-1", "requester-sess")
        hub = _client(url, token_store, "hub-1", "hub-sess", supertoken=True)

        thread, errors = _start_responder(hub, "wait-dm", directed=True, resource="board")
        result = requester.resource_request_dm_and_wait(
            "hub-1",
            job_id="wait-dm",
            resource="board",
            params={"y": 2},
            session_id="hub-sess",
            expected_sender="hub-1",
            timeout=5,
            poll_interval=0.02,
        )
        thread.join(5)

        assert not thread.is_alive()
        assert errors == []
        assert result["kind"] == "resource.result"
        assert result["resource"] == "board"
        assert result["result"] == {"ok": True}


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
