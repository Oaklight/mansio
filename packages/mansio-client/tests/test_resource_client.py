"""Unit tests for the client-side resource envelope helper."""

from __future__ import annotations

import json

import pytest
from mansio_client.resource import (
    RESOURCE_JSON_MAX_BYTES,
    ResourceEnvelopeError,
    ResourceMixin,
    ResourceWaitTimeout,
    _check_total_metadata_size,
    build_request,
    build_result,
    validate_result,
)
from mansio_client.semantic import SemanticMixin
from mansio_client.transport import MansioAPIError
from mansio_core.contracts import MAX_METADATA_BYTES
from mansio_core.types import Message

_REQUEST_ID = "01a00000-0000-7000-8000-000000000000"
_HUB_REPLY = "dm:hub-1:requester-1:requester-sess"


class _RecordingClient(ResourceMixin):
    def __init__(self, user_id: str = "requester-1", session_id: str | None = "requester-sess"):
        self._user_id = user_id
        self._session_id = session_id
        self.calls: list[dict] = []
        self.read_calls: list[dict] = []
        self.read_results: list[list[Message]] = []
        self.read_error: BaseException | None = None
        self.events: list[str] = []
        self.next_message_id: str | None = None
        self.fail_next_send = False

    def _message_id(self) -> str:
        if self.next_message_id is not None:
            message_id = self.next_message_id
            self.next_message_id = None
            return message_id
        return f"msg-{len(self.calls)}"

    def channel_send(
        self,
        channel: str,
        content: str,
        msg_type: str = "chat",
        metadata: dict | None = None,
        parent_id: str | None = None,
        intent: str | None = None,
    ) -> str:
        if self.fail_next_send:
            self.fail_next_send = False
            raise RuntimeError("send failed")
        self.events.append("send")
        self.calls.append(
            {
                "channel": channel,
                "content": content,
                "msg_type": msg_type,
                "metadata": metadata,
            }
        )
        return self._message_id()

    def dm_send(
        self,
        to_user: str,
        content: str,
        *,
        session_id: str | None = None,
        msg_type: str = "chat",
        metadata: dict | None = None,
    ) -> str:
        self.calls.append(
            {
                "to_user": to_user,
                "session_id": session_id,
                "content": content,
                "msg_type": msg_type,
                "metadata": metadata,
            }
        )
        return self._message_id()

    def channel_read(
        self,
        channel: str,
        limit: int = 10,
        after: str | None = None,
        order: str = "newest",
        **_: object,
    ) -> list[Message]:
        self.read_calls.append({"channel": channel, "limit": limit, "after": after, "order": order})
        self.events.append("read")
        if self.read_error is not None:
            raise self.read_error
        if self.read_results:
            return self.read_results.pop(0)
        return []


def _valid_request(**overrides) -> dict:
    values = {
        "job_id": "job-1",
        "requester": "requester-1",
        "resource": "tool",
        "reply_to": _HUB_REPLY,
        "params": {"x": 1},
    }
    values.update(overrides)
    return build_request(**values)


def _valid_result(**overrides) -> dict:
    values = {
        "job_id": "job-1",
        "requester": "requester-1",
        "resource": "tool",
        "request_msg_id": _REQUEST_ID,
        "status": "succeeded",
        "result": {"ok": True},
    }
    values.update(overrides)
    return build_result(**values)


def _message(
    metadata: dict,
    *,
    sender: str = "hub-1",
    message_id: str = "result-1",
    channel: str = _HUB_REPLY,
) -> Message:
    return Message(
        id=message_id,
        channel=channel,
        sender=sender,
        msg_type="resource",
        payload="",
        timestamp="2026-12-05T00:00:00Z",
        metadata=metadata,
    )


class TestBuildRequest:
    def test_requested_request_builds_the_envelope(self) -> None:
        metadata = _valid_request()

        assert metadata == {
            "kind": "resource.request",
            "schema_version": 1,
            "job_id": "job-1",
            "requester": "requester-1",
            "resource": "tool",
            "status": "requested",
            "params": {"x": 1},
            "reply_to": _HUB_REPLY,
        }

    def test_cancel_may_omit_reply_to_and_params(self) -> None:
        metadata = build_request(
            job_id="job-1",
            requester="requester-1",
            resource="board",
            status="cancel",
        )

        assert metadata["status"] == "cancel"
        assert "reply_to" not in metadata
        assert "params" not in metadata

    def test_params_ref_is_an_alternative_to_params(self) -> None:
        metadata = _valid_request(params=None, params_ref="artifact:params")

        assert metadata["params_ref"] == "artifact:params"
        assert "params" not in metadata

    @pytest.mark.parametrize("value", ["", "Bad Id", "agent_1", 1, None])
    def test_requester_must_be_a_valid_user_id(self, value: object) -> None:
        with pytest.raises(ResourceEnvelopeError, match="requester"):
            _valid_request(requester=value)

    @pytest.mark.parametrize("value", ["", "gpu", 1, None])
    def test_resource_enum_is_enforced(self, value: object) -> None:
        with pytest.raises(ResourceEnvelopeError, match="resource"):
            _valid_request(resource=value)

    @pytest.mark.parametrize("value", ["running", "succeeded", "", None])
    def test_request_status_is_per_kind(self, value: object) -> None:
        with pytest.raises(ResourceEnvelopeError, match="status"):
            _valid_request(status=value)

    @pytest.mark.parametrize("value", ["", "   ", 1, None])
    def test_job_id_must_be_non_empty(self, value: object) -> None:
        with pytest.raises(ResourceEnvelopeError, match="job_id"):
            _valid_request(job_id=value)

    def test_job_id_uses_the_shared_grammar(self) -> None:
        assert _valid_request(job_id="A" * 128)["job_id"] == "A" * 128
        for value in ("x" * 129, "job id", "job/1", "job:1"):
            with pytest.raises(ResourceEnvelopeError, match="job_id"):
                _valid_request(job_id=value)

    def test_job_id_rejects_a_trailing_newline(self) -> None:
        for value in ("job-1\n", "A" * 128 + "\n"):
            with pytest.raises(ResourceEnvelopeError, match="job_id"):
                _valid_request(job_id=value)
            with pytest.raises(ResourceEnvelopeError, match="job_id"):
                _valid_result(job_id=value)

    def test_total_metadata_cap_matches_the_server_parse_limit(self) -> None:
        assert MAX_METADATA_BYTES == 16384
        with pytest.raises(ResourceEnvelopeError, match=str(MAX_METADATA_BYTES)):
            _check_total_metadata_size({"padding": "x" * MAX_METADATA_BYTES})

    def test_requested_request_requires_reply_to(self) -> None:
        with pytest.raises(ResourceEnvelopeError, match="reply_to"):
            _valid_request(reply_to=None)

    @pytest.mark.parametrize(
        "reply_to",
        ["dm:hub-1:requester-1", "jobs", "dm:hub-1:requester-1:bad session"],
    )
    def test_reply_to_must_be_a_directed_dm(self, reply_to: str) -> None:
        with pytest.raises(ResourceEnvelopeError, match="reply_to"):
            _valid_request(reply_to=reply_to)

    def test_reply_to_must_target_the_sender(self) -> None:
        with pytest.raises(ResourceEnvelopeError, match="target the sender"):
            _valid_request(reply_to="dm:hub-1:other-1:requester-sess")

    def test_requested_request_needs_exactly_one_params_field(self) -> None:
        with pytest.raises(ResourceEnvelopeError, match="exactly one"):
            _valid_request(params=None)
        with pytest.raises(ResourceEnvelopeError, match="exactly one"):
            _valid_request(params={"x": 1}, params_ref="artifact:params")

    @pytest.mark.parametrize("value", ["text", [], 1, True])
    def test_params_must_be_an_object(self, value: object) -> None:
        with pytest.raises(ResourceEnvelopeError, match="params"):
            _valid_request(params=value)

    def test_params_are_capped(self) -> None:
        with pytest.raises(ResourceEnvelopeError, match=str(RESOURCE_JSON_MAX_BYTES)):
            _valid_request(params={"data": "x" * RESOURCE_JSON_MAX_BYTES})

    @pytest.mark.parametrize("value", ["", "   ", 1, None])
    def test_params_ref_must_be_a_non_empty_string(self, value: object) -> None:
        with pytest.raises(ResourceEnvelopeError, match="params_ref"):
            _valid_request(params=None, params_ref=value)

    def test_params_ref_is_capped(self) -> None:
        with pytest.raises(ResourceEnvelopeError, match=str(RESOURCE_JSON_MAX_BYTES)):
            _valid_request(params=None, params_ref="x" * (RESOURCE_JSON_MAX_BYTES + 1))

    @pytest.mark.parametrize("field", ["params", "params_ref"])
    def test_cancel_forbids_params(self, field: str) -> None:
        values = {"params": {"x": 1}} if field == "params" else {"params_ref": "ref"}
        with pytest.raises(ResourceEnvelopeError, match="cancel"):
            build_request(
                job_id="job-1",
                requester="requester-1",
                resource="tool",
                status="cancel",
                **values,
            )

    def test_correlation_is_capped(self) -> None:
        with pytest.raises(ResourceEnvelopeError, match="correlation"):
            _valid_request(correlation="x" * 129)
        assert _valid_request(correlation="flow-1")["correlation"] == "flow-1"


class TestBuildResult:
    def test_succeeded_result_builds_the_envelope(self) -> None:
        metadata = _valid_result()

        assert metadata == {
            "kind": "resource.result",
            "schema_version": 1,
            "job_id": "job-1",
            "requester": "requester-1",
            "resource": "tool",
            "status": "succeeded",
            "request_msg_id": _REQUEST_ID,
            "result": {"ok": True},
        }

    def test_running_result_accepts_progress_and_attempt(self) -> None:
        metadata = build_result(
            job_id="job-1",
            requester="requester-1",
            resource="hpc",
            request_msg_id=_REQUEST_ID,
            status="running",
            attempt=1,
            manager_job_id="mjob-1",
            progress_done=3,
            progress_total=10,
            progress_unit="bytes",
        )

        assert metadata["attempt"] == 1
        assert metadata["manager_job_id"] == "mjob-1"
        assert metadata["progress_done"] == 3

    def test_failed_result_may_carry_error(self) -> None:
        metadata = _valid_result(status="failed", result=None, error="boom")

        assert metadata["error"] == "boom"
        assert "result" not in metadata

    @pytest.mark.parametrize("value", ["requested", "cancel", "", None])
    def test_result_status_is_per_kind(self, value: object) -> None:
        with pytest.raises(ResourceEnvelopeError, match="status"):
            _valid_result(status=value)

    @pytest.mark.parametrize("value", ["msg-1", "01a00000-0000-7000-8000", "", 1, None])
    def test_request_msg_id_must_be_uuid_shaped(self, value: object) -> None:
        with pytest.raises(ResourceEnvelopeError, match="request_msg_id"):
            _valid_result(request_msg_id=value)

    @pytest.mark.parametrize("field", ["attempt", "manager_job_id"])
    def test_attempt_and_manager_must_pair(self, field: str) -> None:
        values = {"attempt": 1} if field == "attempt" else {"manager_job_id": "mjob-1"}
        with pytest.raises(ResourceEnvelopeError, match="travel together"):
            _valid_result(**values)

    @pytest.mark.parametrize("value", [True, False, -1, 1.5, "1"])
    def test_attempt_must_be_a_non_negative_int(self, value: object) -> None:
        with pytest.raises(ResourceEnvelopeError, match="attempt"):
            _valid_result(attempt=value, manager_job_id="mjob-1")

    @pytest.mark.parametrize("value", ["", "   ", 1])
    def test_manager_job_id_must_be_non_empty(self, value: object) -> None:
        with pytest.raises(ResourceEnvelopeError, match="manager_job_id"):
            _valid_result(attempt=1, manager_job_id=value)

    def test_running_result_requires_attempt(self) -> None:
        with pytest.raises(ResourceEnvelopeError, match="running"):
            _valid_result(status="running", result=None)

    def test_hpc_result_requires_attempt(self) -> None:
        with pytest.raises(ResourceEnvelopeError, match="hpc"):
            _valid_result(resource="hpc")

    def test_hpc_result_accepts_attempt(self) -> None:
        metadata = _valid_result(resource="hpc", attempt=1, manager_job_id="mjob-1")
        assert metadata["attempt"] == 1

    def test_result_and_result_ref_are_exclusive(self) -> None:
        with pytest.raises(ResourceEnvelopeError, match="mutually exclusive"):
            _valid_result(result={"ok": True}, result_ref="artifact:out")

    def test_succeeded_requires_a_result(self) -> None:
        with pytest.raises(ResourceEnvelopeError, match="succeeded"):
            _valid_result(result=None)

    def test_running_forbids_result(self) -> None:
        with pytest.raises(ResourceEnvelopeError, match="running"):
            _valid_result(
                status="running",
                result={"ok": True},
                attempt=1,
                manager_job_id="mjob-1",
            )

    @pytest.mark.parametrize("value", ["text", [], 1, True])
    def test_result_must_be_an_object(self, value: object) -> None:
        with pytest.raises(ResourceEnvelopeError, match="result"):
            _valid_result(result=value)

    def test_result_is_capped(self) -> None:
        with pytest.raises(ResourceEnvelopeError, match=str(RESOURCE_JSON_MAX_BYTES)):
            _valid_result(result={"data": "x" * RESOURCE_JSON_MAX_BYTES})

    @pytest.mark.parametrize("value", ["", "   ", 1])
    def test_result_ref_must_be_non_empty(self, value: object) -> None:
        with pytest.raises(ResourceEnvelopeError, match="result_ref"):
            _valid_result(result=None, result_ref=value)

    def test_result_ref_is_capped(self) -> None:
        with pytest.raises(ResourceEnvelopeError, match=str(RESOURCE_JSON_MAX_BYTES)):
            _valid_result(
                result=None,
                result_ref="x" * (RESOURCE_JSON_MAX_BYTES + 1),
            )

    def test_job_id_uses_the_shared_grammar(self) -> None:
        with pytest.raises(ResourceEnvelopeError, match="job_id"):
            _valid_result(job_id="job/1")

    def test_request_msg_id_rejects_a_trailing_newline(self) -> None:
        with pytest.raises(ResourceEnvelopeError, match="request_msg_id"):
            _valid_result(request_msg_id=_REQUEST_ID + "\n")

    def test_total_metadata_is_capped(self) -> None:
        with pytest.raises(ResourceEnvelopeError, match=str(MAX_METADATA_BYTES)):
            _valid_result(
                status="failed",
                result={"data": "x" * (RESOURCE_JSON_MAX_BYTES - 30)},
                error="e" * RESOURCE_JSON_MAX_BYTES,
            )

    def test_total_metadata_accepts_exactly_the_cap(self) -> None:
        result = {"data": "x" * (RESOURCE_JSON_MAX_BYTES - 12)}
        probe = _valid_result(status="failed", result=result, error="e")
        overhead = len(json.dumps(probe, ensure_ascii=False).encode()) - 1
        error_length = MAX_METADATA_BYTES - overhead
        assert 0 < error_length <= RESOURCE_JSON_MAX_BYTES

        exact = _valid_result(status="failed", result=result, error="e" * error_length)
        assert len(json.dumps(exact, ensure_ascii=False).encode()) == MAX_METADATA_BYTES

        with pytest.raises(ResourceEnvelopeError, match=str(MAX_METADATA_BYTES)):
            _valid_result(status="failed", result=result, error="e" * (error_length + 1))

    def test_progress_is_only_allowed_on_running(self) -> None:
        with pytest.raises(ResourceEnvelopeError, match="progress"):
            _valid_result(progress_done=1)

    @pytest.mark.parametrize("value", [True, -1, 1.5, "1"])
    def test_progress_counters_are_non_negative_ints(self, value: object) -> None:
        with pytest.raises(ResourceEnvelopeError, match="progress_done"):
            build_result(
                job_id="job-1",
                requester="requester-1",
                resource="tool",
                request_msg_id=_REQUEST_ID,
                status="running",
                attempt=1,
                manager_job_id="mjob-1",
                progress_done=value,
            )

    @pytest.mark.parametrize("value", ["", "   ", 1])
    def test_progress_unit_must_be_non_empty(self, value: object) -> None:
        with pytest.raises(ResourceEnvelopeError, match="progress_unit"):
            build_result(
                job_id="job-1",
                requester="requester-1",
                resource="tool",
                request_msg_id=_REQUEST_ID,
                status="running",
                attempt=1,
                manager_job_id="mjob-1",
                progress_unit=value,
            )

    def test_progress_unit_is_capped(self) -> None:
        with pytest.raises(ResourceEnvelopeError, match=str(RESOURCE_JSON_MAX_BYTES)):
            build_result(
                job_id="job-1",
                requester="requester-1",
                resource="tool",
                request_msg_id=_REQUEST_ID,
                status="running",
                attempt=1,
                manager_job_id="mjob-1",
                progress_unit="x" * (RESOURCE_JSON_MAX_BYTES + 1),
            )

    def test_error_is_only_allowed_on_failed(self) -> None:
        with pytest.raises(ResourceEnvelopeError, match="error"):
            _valid_result(error="boom")

    @pytest.mark.parametrize("value", ["", "   ", 1])
    def test_error_must_be_non_empty(self, value: object) -> None:
        with pytest.raises(ResourceEnvelopeError, match="error"):
            _valid_result(status="failed", result=None, error=value)

    def test_error_is_capped(self) -> None:
        with pytest.raises(ResourceEnvelopeError, match=str(RESOURCE_JSON_MAX_BYTES)):
            _valid_result(
                status="failed",
                result=None,
                error="x" * (RESOURCE_JSON_MAX_BYTES + 1),
            )

    def test_reply_to_echo_must_match_sender_and_requester(self) -> None:
        with pytest.raises(ResourceEnvelopeError, match="hub-to-requester"):
            _valid_result(
                sender="hub-1",
                reply_to="dm:other-1:requester-1:requester-sess",
            )
        with pytest.raises(ResourceEnvelopeError, match="hub-to-requester"):
            _valid_result(
                sender="hub-1",
                reply_to="dm:hub-1:other-1:requester-sess",
            )

    def test_reply_to_echo_is_accepted(self) -> None:
        metadata = _valid_result(sender="hub-1", reply_to=_HUB_REPLY)
        assert metadata["reply_to"] == _HUB_REPLY

    def test_reply_to_requires_a_sender(self) -> None:
        with pytest.raises(ResourceEnvelopeError, match="sender"):
            _valid_result(reply_to=_HUB_REPLY)

    def test_correlation_is_capped(self) -> None:
        with pytest.raises(ResourceEnvelopeError, match="correlation"):
            _valid_result(correlation="x" * 129)


class TestResourceManager:
    def _manager(self, **kwargs):
        client = _RecordingClient(user_id="hub-1", session_id="hub-sess", **kwargs)
        return client, client.resource_manager()

    def test_publish_terminal_sends_to_the_reply_to_dm(self) -> None:
        client, manager = self._manager()
        metadata = manager.build_result(
            job_id="job-1",
            requester="requester-1",
            resource="tool",
            request_msg_id=_REQUEST_ID,
            status="succeeded",
            result={"ok": True},
            reply_to=_HUB_REPLY,
        )

        assert manager.publish_terminal(metadata) == "msg-1"
        assert client.calls == [
            {
                "channel": _HUB_REPLY,
                "content": "resource result succeeded",
                "msg_type": "resource",
                "metadata": metadata,
            }
        ]

    def test_publish_terminal_sends_exactly_once(self) -> None:
        client, manager = self._manager()
        metadata = manager.build_result(
            job_id="job-1",
            requester="requester-1",
            resource="tool",
            request_msg_id=_REQUEST_ID,
            status="failed",
            error="boom",
            reply_to=_HUB_REPLY,
        )

        assert manager.publish_terminal(metadata) == "msg-1"
        assert manager.publish_terminal(metadata) is None
        assert len(client.calls) == 1

    def test_higher_attempt_supersedes_lower_and_equal_attempts(self) -> None:
        client, manager = self._manager()

        def terminal(attempt: int | None) -> dict:
            values: dict = {
                "job_id": "job-1",
                "requester": "requester-1",
                "resource": "tool",
                "request_msg_id": _REQUEST_ID,
                "status": "failed",
                "error": "boom",
                "reply_to": _HUB_REPLY,
            }
            if attempt is not None:
                values["attempt"] = attempt
                values["manager_job_id"] = "mjob-1"
            return manager.build_result(**values)

        sync = terminal(None)
        first = terminal(1)
        second = terminal(2)

        assert manager.publish_terminal(sync) == "msg-1"
        assert manager.publish_terminal(sync) is None
        assert manager.publish_terminal(first) == "msg-2"
        assert manager.publish_terminal(first) is None
        assert manager.publish_terminal(second) == "msg-3"
        assert manager.publish_terminal(first) is None
        assert len(client.calls) == 3

    def test_publish_terminal_requires_a_terminal_status(self) -> None:
        _client, manager = self._manager()
        metadata = manager.build_result(
            job_id="job-1",
            requester="requester-1",
            resource="tool",
            request_msg_id=_REQUEST_ID,
            status="running",
            attempt=1,
            manager_job_id="mjob-1",
        )

        with pytest.raises(ResourceEnvelopeError, match="terminal"):
            manager.publish_terminal(metadata)

    def test_publish_without_reply_to_needs_a_channel(self) -> None:
        client, manager = self._manager()
        metadata = manager.build_result(
            job_id="job-1",
            requester="requester-1",
            resource="tool",
            request_msg_id=_REQUEST_ID,
            status="succeeded",
            result={"ok": True},
        )

        with pytest.raises(ResourceEnvelopeError, match="channel"):
            manager.publish_terminal(metadata)
        assert manager.publish_terminal(metadata, channel="fallback") == "msg-1"
        assert client.calls[0]["channel"] == "fallback"

    def test_publish_rejects_a_non_directed_reply_to(self) -> None:
        _client, manager = self._manager()
        metadata = _valid_result(sender="hub-1", reply_to=_HUB_REPLY)
        metadata["reply_to"] = "dm:hub-1:requester-1"

        with pytest.raises(ResourceEnvelopeError, match="directed DM"):
            manager.publish(metadata)

    def test_failed_send_does_not_mark_the_terminal_sent(self) -> None:
        client, manager = self._manager()
        metadata = manager.build_result(
            job_id="job-1",
            requester="requester-1",
            resource="tool",
            request_msg_id=_REQUEST_ID,
            status="succeeded",
            result={"ok": True},
            reply_to=_HUB_REPLY,
        )
        client.fail_next_send = True

        with pytest.raises(RuntimeError):
            manager.publish_terminal(metadata)
        assert manager.publish_terminal(metadata) == "msg-1"

    def test_failed_publish_does_not_advance_the_guard(self) -> None:
        client, manager = self._manager()

        def terminal(attempt: int) -> dict:
            return manager.build_result(
                job_id="job-1",
                requester="requester-1",
                resource="tool",
                request_msg_id=_REQUEST_ID,
                status="failed",
                error="boom",
                attempt=attempt,
                manager_job_id="mjob-1",
                reply_to=_HUB_REPLY,
            )

        first = terminal(1)
        second = terminal(2)
        assert manager.publish_terminal(first) == "msg-1"

        client.fail_next_send = True
        with pytest.raises(RuntimeError):
            manager.publish_terminal(second)

        assert manager.publish_terminal(second) == "msg-2"
        assert manager.publish_terminal(first) is None
        assert len(client.calls) == 2

    def test_the_manager_is_cached_per_client(self) -> None:
        client = _RecordingClient()
        assert client.resource_manager() is client.resource_manager()


class TestWaitForResult:
    def test_returns_only_the_matching_terminal(self) -> None:
        client = _RecordingClient()
        other_request = "01a00000-0000-7000-8000-000000000001"
        unrelated = _valid_result(request_msg_id=other_request)
        running = _valid_result(
            status="running",
            result=None,
            attempt=1,
            manager_job_id="mjob-1",
        )
        wrong_requester = _valid_result(requester="other-1")
        matching = _valid_result()
        client.read_results = [
            [
                _message(unrelated),
                _message(running),
                _message(wrong_requester),
                _message(matching, sender="imposter"),
                _message(matching),
            ]
        ]

        result = client.resource_manager().wait_for_result(
            _REQUEST_ID,
            reply_channel=_HUB_REPLY,
            expected_sender="hub-1",
            timeout=0,
        )

        assert result == matching
        assert len(client.read_calls) == 1
        assert client.read_calls[0]["after"] is None

    def test_pages_with_a_request_local_cursor(self) -> None:
        client = _RecordingClient()
        other_request = "01a00000-0000-7000-8000-000000000001"
        client.read_results = [
            [_message(_valid_result(request_msg_id=other_request), message_id="m1")],
            [_message(_valid_result(), message_id="m2")],
        ]

        result = client.resource_manager().wait_for_result(
            _REQUEST_ID,
            reply_channel=_HUB_REPLY,
            timeout=0,
            limit=1,
        )

        assert result["result"] == {"ok": True}
        assert [call["after"] for call in client.read_calls] == [None, "m1"]

    def test_times_out_without_a_match(self) -> None:
        client = _RecordingClient()
        client.read_results = [[_message(_valid_result(requester="other-1"))]]

        with pytest.raises(ResourceWaitTimeout) as exc:
            client.resource_manager().wait_for_result(
                _REQUEST_ID,
                reply_channel=_HUB_REPLY,
                timeout=0,
            )

        assert exc.value.request_msg_id == _REQUEST_ID
        assert exc.value.requester == "requester-1"
        assert exc.value.timeout == 0

    def test_rejects_a_reply_dm_scoped_to_another_session(self) -> None:
        client = _RecordingClient()

        with pytest.raises(ResourceEnvelopeError, match="session"):
            client.resource_manager().wait_for_result(
                _REQUEST_ID,
                reply_channel="dm:hub-1:requester-1:other-sess",
                timeout=0,
            )

        assert client.read_calls == []

    def test_rejects_an_invalid_matching_terminal(self) -> None:
        client = _RecordingClient()
        invalid = _valid_result()
        invalid["result"] = "text"
        client.read_results = [[_message(invalid)]]

        with pytest.raises(ResourceEnvelopeError, match="result"):
            client.resource_manager().wait_for_result(
                _REQUEST_ID,
                reply_channel=_HUB_REPLY,
                timeout=0,
            )

    @pytest.mark.parametrize(
        "overrides",
        [
            {"timeout": float("nan")},
            {"timeout": float("inf")},
            {"timeout": float("-inf")},
            {"timeout": 10**10000},
            {"poll_interval": float("nan")},
            {"poll_interval": float("inf")},
            {"poll_interval": 0},
            {"limit": 0},
            {"after": ""},
        ],
    )
    def test_rejects_invalid_controls_before_reading(self, overrides: dict) -> None:
        client = _RecordingClient()
        options = {"timeout": 5, "poll_interval": 0.01, "limit": 10}
        options.update(overrides)

        with pytest.raises(ValueError, match="finite|positive|after"):
            client.resource_manager().wait_for_result(
                _REQUEST_ID,
                reply_channel=_HUB_REPLY,
                **options,
            )

        assert client.read_calls == []

    def test_job_id_must_match(self) -> None:
        client = _RecordingClient()
        wrong_job = _valid_result(job_id="other-job")
        matching = _valid_result(job_id="job-1")
        client.read_results = [[_message(wrong_job), _message(matching)]]

        result = client.resource_manager().wait_for_result(
            _REQUEST_ID,
            reply_channel=_HUB_REPLY,
            job_id="job-1",
            timeout=0,
        )

        assert result == matching

    def test_terminal_result_on_another_channel_is_ignored(self) -> None:
        client = _RecordingClient()
        other_session = "dm:hub-1:requester-1:other-sess"
        wrong_session = _valid_result(result={"ok": False})
        matching = _valid_result(result={"ok": True})
        client.read_results = [
            [_message(wrong_session, message_id="wrong-1", channel=other_session)],
            [_message(matching, message_id="right-1")],
        ]

        result = client.resource_manager().wait_for_result(
            _REQUEST_ID,
            reply_channel=_HUB_REPLY,
            timeout=5,
            poll_interval=0.01,
        )

        assert result == matching

    def test_transport_error_propagates(self) -> None:
        client = _RecordingClient()
        client.read_error = MansioAPIError(503, "unavailable")

        with pytest.raises(MansioAPIError) as exc:
            client.resource_manager().wait_for_result(
                _REQUEST_ID,
                reply_channel=_HUB_REPLY,
                timeout=0,
            )

        assert exc.value.status_code == 503

    def test_nonpositive_remaining_timeout_does_not_sleep(self, monkeypatch) -> None:
        client = _RecordingClient()
        ticks = iter([0.0, 1.0])
        monkeypatch.setattr("mansio_client.resource.time.monotonic", lambda: next(ticks))
        monkeypatch.setattr(
            "mansio_client.resource.time.sleep",
            lambda _seconds: pytest.fail("sleep must not receive a non-positive value"),
        )

        with pytest.raises(ResourceWaitTimeout):
            client.resource_manager().wait_for_result(
                _REQUEST_ID,
                reply_channel=_HUB_REPLY,
                timeout=1.0,
            )

    def test_validate_result_rejects_a_non_result_envelope(self) -> None:
        with pytest.raises(ResourceEnvelopeError, match="kind"):
            validate_result(_valid_request())
        with pytest.raises(ResourceEnvelopeError, match="schema_version"):
            validate_result({**_valid_result(), "schema_version": 2})


class TestResourceMixin:
    def test_resource_request_uses_channel_send(self) -> None:
        client = _RecordingClient()
        message_id = client.resource_request(
            "jobs",
            job_id="job-1",
            resource="tool",
            hub="hub-1",
            params={"x": 1},
        )

        assert message_id == "msg-1"
        call = client.calls[0]
        assert call["channel"] == "jobs"
        assert call["msg_type"] == "resource"
        assert call["metadata"]["requester"] == "requester-1"
        assert call["metadata"]["reply_to"] == _HUB_REPLY

    def test_resource_request_accepts_an_explicit_reply_to(self) -> None:
        client = _RecordingClient()
        reply_to = "dm:hub-1:requester-1:other-sess"

        client.resource_request(
            "jobs", job_id="job-1", resource="tool", reply_to=reply_to, params={}
        )

        assert client.calls[0]["metadata"]["reply_to"] == reply_to

    def test_resource_request_and_wait_returns_the_matching_result(self) -> None:
        client = _RecordingClient()
        client.next_message_id = _REQUEST_ID
        expected = _valid_result()
        client.read_results = [
            [_message(expected, message_id="cursor-1")],
            [_message(expected, message_id="result-1")],
        ]

        result = client.resource_request_and_wait(
            "jobs",
            job_id="job-1",
            resource="tool",
            hub="hub-1",
            params={"x": 1},
            timeout=0,
        )

        assert result == expected
        assert client.calls[0]["channel"] == "jobs"
        assert client.calls[0]["metadata"]["reply_to"] == _HUB_REPLY
        assert client.read_calls[0] == {
            "channel": _HUB_REPLY,
            "limit": 1,
            "after": None,
            "order": "newest",
        }
        assert client.read_calls[1]["after"] == "cursor-1"
        assert client.events[:2] == ["read", "send"]

    def test_request_and_wait_needs_reply_context_before_sending(self) -> None:
        client = _RecordingClient(session_id=None)

        with pytest.raises(ResourceEnvelopeError, match="reply_to"):
            client.resource_request_and_wait("jobs", job_id="job-1", resource="tool")

        assert client.calls == []

    @pytest.mark.parametrize(
        "overrides",
        [
            {"timeout": float("nan")},
            {"timeout": float("inf")},
            {"poll_interval": float("nan")},
            {"limit": 0},
            {"expected_sender": ""},
            {"reply_to": "dm:hub-1:requester-1:other-sess"},
            {"session_id": "bad session"},
            {"job_id": "job/1"},
            {"params": "not-an-object"},
            {"resource": "gpu"},
        ],
    )
    def test_channel_request_and_wait_validates_before_sending(self, overrides: dict) -> None:
        client = _RecordingClient()
        arguments = {
            "job_id": "job-1",
            "resource": "tool",
            "hub": "hub-1",
            "params": {},
        }
        arguments.update(overrides)

        with pytest.raises(ValueError):
            client.resource_request_and_wait("jobs", **arguments)

        assert client.calls == []
        assert client.read_calls == []

    def test_cancel_request_may_omit_reply_to(self) -> None:
        client = _RecordingClient()
        client.resource_request("jobs", job_id="job-1", resource="tool", status="cancel")

        assert "reply_to" not in client.calls[0]["metadata"]

    def test_requested_resource_needs_reply_context(self) -> None:
        client = _RecordingClient(session_id=None)
        with pytest.raises(ResourceEnvelopeError, match="reply_to"):
            client.resource_request("jobs", job_id="job-1", resource="tool")

    def test_resource_request_dm_uses_dm_send(self) -> None:
        client = _RecordingClient()
        message_id = client.resource_request_dm(
            "hub-1", job_id="job-1", resource="board", params={"x": 1}
        )

        assert message_id == "msg-1"
        call = client.calls[0]
        assert call["to_user"] == "hub-1"
        assert call["msg_type"] == "resource"
        assert call["metadata"]["reply_to"] == _HUB_REPLY

    def test_resource_request_dm_and_wait_reads_the_directed_reply(self) -> None:
        client = _RecordingClient()
        client.next_message_id = _REQUEST_ID
        expected = _valid_result(resource="board")
        client.read_results = [
            [_message(expected, message_id="cursor-1")],
            [_message(expected, message_id="result-1")],
        ]

        result = client.resource_request_dm_and_wait(
            "hub-1",
            job_id="job-1",
            resource="board",
            params={"x": 1},
            session_id="hub-sess",
            timeout=0,
        )

        assert result == expected
        assert client.calls[0]["to_user"] == "hub-1"
        assert client.calls[0]["session_id"] == "hub-sess"
        assert client.calls[0]["metadata"]["reply_to"] == _HUB_REPLY
        assert client.read_calls[0]["order"] == "newest"
        assert client.read_calls[1]["after"] == "cursor-1"

    @pytest.mark.parametrize(
        ("to_user", "overrides"),
        [
            ("hub-1", {"timeout": float("inf")}),
            ("hub-1", {"poll_interval": float("nan")}),
            ("hub-1", {"session_id": "bad session"}),
            ("Bad User", {}),
            ("hub-1", {"reply_to": "dm:hub-1:requester-1:other-sess"}),
            ("hub-1", {"params": "not-an-object"}),
        ],
    )
    def test_dm_request_and_wait_validates_before_sending(
        self, to_user: str, overrides: dict
    ) -> None:
        client = _RecordingClient()
        arguments = {
            "job_id": "job-1",
            "resource": "tool",
            "params": {},
        }
        arguments.update(overrides)

        with pytest.raises(ValueError):
            client.resource_request_dm_and_wait(to_user, **arguments)

        assert client.calls == []
        assert client.read_calls == []

    def test_resource_request_dm_targets_a_hub_session(self) -> None:
        client = _RecordingClient()
        client.resource_request_dm("hub-1", job_id="job-1", resource="tool", session_id="hub-sess")

        assert client.calls[0]["session_id"] == "hub-sess"

    def test_dm_request_without_a_session_needs_reply_to(self) -> None:
        client = _RecordingClient(session_id=None)
        with pytest.raises(ResourceEnvelopeError, match="reply_to"):
            client.resource_request_dm("hub-1", job_id="job-1", resource="tool")

        client.resource_request_dm("hub-1", job_id="job-1", resource="tool", reply_to=_HUB_REPLY)
        assert client.calls[0]["metadata"]["reply_to"] == _HUB_REPLY


class TestDMSendPassThrough:
    def test_dm_send_passes_msg_type_and_metadata(self) -> None:
        class _Client(SemanticMixin):
            def __init__(self) -> None:
                self._user_id = "requester-1"
                self.seen: dict = {}

            def channel_send(
                self,
                channel: str,
                content: str,
                msg_type: str = "chat",
                metadata: dict | None = None,
                parent_id: str | None = None,
                intent: str | None = None,
            ) -> str:
                self.seen = {
                    "channel": channel,
                    "content": content,
                    "msg_type": msg_type,
                    "metadata": metadata,
                }
                return "msg-1"

        client = _Client()
        metadata = _valid_request()

        assert client.dm_send("hub-1", "body", msg_type="resource", metadata=metadata) == "msg-1"
        assert client.seen["channel"] == "dm:hub-1:requester-1"
        assert client.seen["msg_type"] == "resource"
        assert client.seen["metadata"] == metadata
