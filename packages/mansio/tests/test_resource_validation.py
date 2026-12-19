"""HTTP-level tests for resource envelope metadata validation."""

from __future__ import annotations

import pytest
from conftest import create_project_namespace, http_create_channel, http_create_namespace
from mansio._vendor.httpclient import Client as HttpClient

_RESOURCE_REQUEST_ID = "01a00000-0000-7000-8000-000000000000"
_RESOURCE_CHANNEL = "project:resource/validation"


@pytest.fixture(autouse=True)
def _resource_stream(server_url):
    """Provision the namespaced stream these HTTP tests publish to."""
    status, _ = http_create_namespace(server_url, name="resource", owner="tester")
    assert status == 201
    status, _ = http_create_channel(server_url, _RESOURCE_CHANNEL, owner="tester")
    assert status == 201
    return server_url


def _metadata(kind: str, status: str, **extra: object) -> dict:
    metadata: dict = {
        "kind": kind,
        "schema_version": 1,
        "job_id": "job-1",
        "status": status,
        "requester": "tester",
        "resource": "tool",
    }
    if kind == "resource.request":
        if status == "requested":
            metadata["reply_to"] = "dm:hub-1:tester:sess-1"
            if "params" not in extra and "params_ref" not in extra:
                metadata["params"] = {"x": 1}
    else:
        metadata["request_msg_id"] = _RESOURCE_REQUEST_ID
    metadata.update(extra)
    return metadata


def _publish(http: HttpClient, url: str, metadata: dict, msg_type: str = "resource"):
    return http.post(
        f"{url}/v1/publish",
        json={
            "channel": _RESOURCE_CHANNEL,
            "sender": "tester",
            "msg_type": msg_type,
            "payload": "resource envelope",
            "metadata": metadata,
        },
    )


class TestResourceEnvelopeHTTP:
    @pytest.mark.parametrize(
        "metadata",
        [
            {"kind": "resource.request", "job_id": "job-1", "status": "requested"},
            {"kind": "resource.result", "job_id": "job-1", "status": "succeeded"},
        ],
    )
    def test_resource_without_schema_version_is_rejected(
        self, server_url: str, metadata: dict
    ) -> None:
        http = HttpClient()
        resp = _publish(http, server_url, metadata)
        assert resp.status_code == 400
        assert "metadata.schema_version" in resp.json()["message"]
        http.close()

    def test_valid_request_is_accepted(self, server_url: str) -> None:
        http = HttpClient()
        resp = _publish(
            http,
            server_url,
            _metadata("resource.request", "requested"),
        )
        assert resp.status_code == 200
        http.close()

    def test_valid_succeeded_result_needs_result(self, server_url: str) -> None:
        http = HttpClient()
        missing = _publish(
            http,
            server_url,
            _metadata("resource.result", "succeeded"),
        )
        assert missing.status_code == 400
        assert "metadata.result" in missing.json()["message"]

        present = _publish(
            http,
            server_url,
            _metadata("resource.result", "succeeded", result={"ok": True}),
        )
        assert present.status_code == 200
        http.close()

    @pytest.mark.parametrize("status", ["failed", "cancelled"])
    def test_failed_and_cancelled_results_may_omit_result(
        self, server_url: str, status: str
    ) -> None:
        http = HttpClient()
        resp = _publish(http, server_url, _metadata("resource.result", status))
        assert resp.status_code == 200
        http.close()

    @pytest.mark.parametrize(
        ("kind", "status"),
        [
            ("resource.request", "running"),
            ("resource.request", "succeeded"),
            ("resource.result", "requested"),
            ("resource.result", "cancel"),
        ],
    )
    def test_cross_kind_status_is_rejected(self, server_url: str, kind: str, status: str) -> None:
        http = HttpClient()
        resp = _publish(http, server_url, _metadata(kind, status))
        assert resp.status_code == 400
        assert "metadata.status" in resp.json()["message"]
        http.close()

    def test_unknown_status_is_rejected(self, server_url: str) -> None:
        http = HttpClient()
        resp = _publish(
            http,
            server_url,
            _metadata("resource.request", "submitted"),
        )
        assert resp.status_code == 400
        assert "metadata.status" in resp.json()["message"]
        http.close()

    def test_request_cannot_carry_result(self, server_url: str) -> None:
        http = HttpClient()
        resp = _publish(
            http,
            server_url,
            _metadata("resource.request", "requested", result={"ok": True}),
        )
        assert resp.status_code == 400
        assert "metadata.result" in resp.json()["message"]
        http.close()

    @pytest.mark.parametrize("value", ["text", [], 1])
    def test_result_must_be_an_object(self, server_url: str, value: object) -> None:
        http = HttpClient()
        resp = _publish(
            http,
            server_url,
            _metadata("resource.result", "succeeded", result=value),
        )
        assert resp.status_code == 400
        assert "metadata.result" in resp.json()["message"]
        http.close()

    @pytest.mark.parametrize("value", ["", "   "])
    def test_result_ref_must_be_a_non_empty_string(self, server_url: str, value: str) -> None:
        http = HttpClient()
        resp = _publish(
            http,
            server_url,
            _metadata("resource.result", "succeeded", result_ref=value),
        )
        assert resp.status_code == 400
        assert "metadata.result_ref" in resp.json()["message"]
        http.close()

    def test_result_bytes_are_capped(self, server_url: str) -> None:
        http = HttpClient()
        resp = _publish(
            http,
            server_url,
            _metadata(
                "resource.result",
                "succeeded",
                result={"data": "x" * 9000},
            ),
        )
        assert resp.status_code == 400
        assert "8192" in resp.json()["message"]
        http.close()

    def test_result_ref_bytes_are_capped(self, server_url: str) -> None:
        http = HttpClient()
        resp = _publish(
            http,
            server_url,
            _metadata(
                "resource.result",
                "succeeded",
                result_ref="x" * 9000,
            ),
        )
        assert resp.status_code == 400
        assert "8192" in resp.json()["message"]
        http.close()

    def test_result_and_result_ref_are_mutually_exclusive(self, server_url: str) -> None:
        http = HttpClient()
        resp = _publish(
            http,
            server_url,
            _metadata(
                "resource.result",
                "succeeded",
                result={"ok": True},
                result_ref="artifact:out",
            ),
        )
        assert resp.status_code == 400
        assert "mutually exclusive" in resp.json()["message"]
        http.close()

    def test_non_resource_legacy_metadata_is_unaffected(self, server_url: str) -> None:
        http = HttpClient()
        resp = _publish(
            http,
            server_url,
            {"kind": "review", "reviewer": "bob", "verdict": "changes"},
            msg_type="review",
        )
        assert resp.status_code == 200
        http.close()


class TestResourceEnvelopePhase2HTTP:
    @pytest.mark.parametrize("kind", ["resource.request", "resource.result"])
    def test_requester_is_required(self, server_url: str, kind: str) -> None:
        http = HttpClient()
        status = "requested" if kind == "resource.request" else "succeeded"
        resp = _publish(http, server_url, _metadata(kind, status, requester=None))
        assert resp.status_code == 400
        assert "metadata.requester" in resp.json()["message"]
        http.close()

    def test_requester_must_be_a_valid_user_id(self, server_url: str) -> None:
        http = HttpClient()
        resp = _publish(
            http,
            server_url,
            _metadata("resource.result", "succeeded", requester="Bad Id", result={"ok": True}),
        )
        assert resp.status_code == 400
        assert "metadata.requester" in resp.json()["message"]
        http.close()

    def test_privileged_requester_may_differ_from_sender(self, server_url: str) -> None:
        http = HttpClient()
        resp = _publish(
            http,
            server_url,
            _metadata(
                "resource.result",
                "succeeded",
                requester="requester-1",
                reply_to="dm:tester:requester-1:sess-1",
                result={"ok": True},
            ),
        )
        assert resp.status_code == 200
        http.close()

    @pytest.mark.parametrize("kind", ["resource.request", "resource.result"])
    def test_resource_is_required(self, server_url: str, kind: str) -> None:
        http = HttpClient()
        status = "requested" if kind == "resource.request" else "succeeded"
        resp = _publish(http, server_url, _metadata(kind, status, resource=None, result=None))
        assert resp.status_code == 400
        assert "metadata.resource" in resp.json()["message"]
        http.close()

    def test_resource_enum_is_validated(self, server_url: str) -> None:
        http = HttpClient()
        resp = _publish(
            http,
            server_url,
            _metadata("resource.result", "succeeded", resource="gpu", result={"ok": True}),
        )
        assert resp.status_code == 400
        assert "metadata.resource" in resp.json()["message"]
        http.close()

    def test_result_requires_request_msg_id(self, server_url: str) -> None:
        http = HttpClient()
        resp = _publish(
            http,
            server_url,
            _metadata("resource.result", "succeeded", request_msg_id=None, result={"ok": True}),
        )
        assert resp.status_code == 400
        assert "metadata.request_msg_id" in resp.json()["message"]
        http.close()

    def test_request_forbids_request_msg_id(self, server_url: str) -> None:
        http = HttpClient()
        resp = _publish(
            http,
            server_url,
            _metadata(
                "resource.request",
                "requested",
                request_msg_id=_RESOURCE_REQUEST_ID,
            ),
        )
        assert resp.status_code == 400
        assert "metadata.request_msg_id" in resp.json()["message"]
        http.close()

    def test_request_msg_id_must_be_uuid_shaped(self, server_url: str) -> None:
        http = HttpClient()
        resp = _publish(
            http,
            server_url,
            _metadata(
                "resource.result",
                "succeeded",
                request_msg_id="msg-1",
                result={"ok": True},
            ),
        )
        assert resp.status_code == 400
        assert "metadata.request_msg_id" in resp.json()["message"]
        http.close()

    def test_requested_request_requires_reply_to(self, server_url: str) -> None:
        http = HttpClient()
        resp = _publish(
            http,
            server_url,
            _metadata("resource.request", "requested", reply_to=None),
        )
        assert resp.status_code == 400
        assert "metadata.reply_to" in resp.json()["message"]
        http.close()

    @pytest.mark.parametrize(
        "reply_to",
        ["dm:hub-1:tester", "agents", "dm:hub-1:tester:bad session"],
    )
    def test_request_reply_to_must_be_a_directed_dm(self, server_url: str, reply_to: str) -> None:
        http = HttpClient()
        resp = _publish(
            http,
            server_url,
            _metadata("resource.request", "requested", reply_to=reply_to),
        )
        assert resp.status_code == 400
        assert "metadata.reply_to" in resp.json()["message"]
        http.close()

    def test_request_reply_to_must_target_sender(self, server_url: str) -> None:
        http = HttpClient()
        resp = _publish(
            http,
            server_url,
            _metadata("resource.request", "requested", reply_to="dm:hub-1:other-1:sess-1"),
        )
        assert resp.status_code == 400
        assert "must target the sender" in resp.json()["message"]
        http.close()

    def test_cancel_request_may_omit_reply_to(self, server_url: str) -> None:
        http = HttpClient()
        resp = _publish(http, server_url, _metadata("resource.request", "cancel"))
        assert resp.status_code == 200
        http.close()

    @pytest.mark.parametrize(
        "reply_to",
        ["dm:other-1:tester:sess-1", "dm:tester:other-1:sess-1"],
    )
    def test_result_reply_to_echo_must_match_hub_and_requester(
        self, server_url: str, reply_to: str
    ) -> None:
        http = HttpClient()
        resp = _publish(
            http,
            server_url,
            _metadata(
                "resource.result",
                "succeeded",
                reply_to=reply_to,
                result={"ok": True},
            ),
        )
        assert resp.status_code == 400
        assert "metadata.reply_to" in resp.json()["message"]
        http.close()

    def test_result_reply_to_echo_is_optional(self, server_url: str) -> None:
        http = HttpClient()
        resp = _publish(
            http,
            server_url,
            _metadata("resource.result", "succeeded", result={"ok": True}),
        )
        assert resp.status_code == 200
        http.close()

    def test_result_rejects_user_level_reply_to(self, server_url: str) -> None:
        http = HttpClient()
        resp = _publish(
            http,
            server_url,
            _metadata(
                "resource.result",
                "succeeded",
                reply_to="dm:tester:tester",
                result={"ok": True},
            ),
        )
        assert resp.status_code == 400
        assert "directed DM" in resp.json()["message"]
        http.close()

    @pytest.mark.parametrize("field", ["attempt", "manager_job_id"])
    def test_request_forbids_attempt_fields(self, server_url: str, field: str) -> None:
        http = HttpClient()
        resp = _publish(
            http,
            server_url,
            _metadata(
                "resource.request",
                "requested",
                **{field: 1 if field == "attempt" else "job-1"},
            ),
        )
        assert resp.status_code == 400
        assert "metadata.attempt" in resp.json()["message"]
        http.close()

    @pytest.mark.parametrize("field", ["attempt", "manager_job_id"])
    def test_result_attempt_and_manager_must_pair(self, server_url: str, field: str) -> None:
        http = HttpClient()
        resp = _publish(
            http,
            server_url,
            _metadata(
                "resource.result",
                "succeeded",
                result={"ok": True},
                **{field: 1 if field == "attempt" else "job-1"},
            ),
        )
        assert resp.status_code == 400
        assert "must be present together" in resp.json()["message"]
        http.close()

    def test_running_result_requires_attempt_fields(self, server_url: str) -> None:
        http = HttpClient()
        resp = _publish(http, server_url, _metadata("resource.result", "running"))
        assert resp.status_code == 400
        assert "metadata.status='running'" in resp.json()["message"]
        http.close()

    def test_running_result_accepts_attempt_and_progress(self, server_url: str) -> None:
        http = HttpClient()
        resp = _publish(
            http,
            server_url,
            _metadata(
                "resource.result",
                "running",
                attempt=1,
                manager_job_id="job-1",
                progress_done=3,
                progress_total=10,
                progress_unit="bytes",
            ),
        )
        assert resp.status_code == 200
        http.close()

    def test_hpc_result_requires_attempt_fields(self, server_url: str) -> None:
        http = HttpClient()
        resp = _publish(
            http,
            server_url,
            _metadata(
                "resource.result",
                "succeeded",
                resource="hpc",
                result={"ok": True},
            ),
        )
        assert resp.status_code == 400
        assert "resource='hpc'" in resp.json()["message"]
        http.close()

    def test_requested_request_requires_exactly_one_params(self, server_url: str) -> None:
        http = HttpClient()
        missing = _publish(
            http,
            server_url,
            _metadata("resource.request", "requested", params=None),
        )
        assert missing.status_code == 400
        assert "exactly one of" in missing.json()["message"]

        both = _publish(
            http,
            server_url,
            _metadata(
                "resource.request",
                "requested",
                params={"x": 1},
                params_ref="artifact:params",
            ),
        )
        assert both.status_code == 400
        assert "exactly one of" in both.json()["message"]
        http.close()

    def test_params_ref_is_accepted(self, server_url: str) -> None:
        http = HttpClient()
        resp = _publish(
            http,
            server_url,
            _metadata("resource.request", "requested", params_ref="artifact:params"),
        )
        assert resp.status_code == 200
        http.close()

    def test_params_must_be_an_object(self, server_url: str) -> None:
        http = HttpClient()
        resp = _publish(
            http,
            server_url,
            _metadata("resource.request", "requested", params="text"),
        )
        assert resp.status_code == 400
        assert "metadata.params" in resp.json()["message"]
        http.close()

    def test_params_bytes_are_capped(self, server_url: str) -> None:
        http = HttpClient()
        resp = _publish(
            http,
            server_url,
            _metadata(
                "resource.request",
                "requested",
                params={"data": "x" * 8192},
            ),
        )
        assert resp.status_code == 400
        assert "8192" in resp.json()["message"]
        http.close()

    def test_cancel_forbids_params(self, server_url: str) -> None:
        http = HttpClient()
        resp = _publish(
            http,
            server_url,
            _metadata("resource.request", "cancel", params={"x": 1}),
        )
        assert resp.status_code == 400
        assert "metadata.params" in resp.json()["message"]
        http.close()

    def test_result_forbids_params(self, server_url: str) -> None:
        http = HttpClient()
        resp = _publish(
            http,
            server_url,
            _metadata(
                "resource.result",
                "succeeded",
                result={"ok": True},
                params={"x": 1},
            ),
        )
        assert resp.status_code == 400
        assert "metadata.params" in resp.json()["message"]
        http.close()

    def test_request_forbids_progress_and_error(self, server_url: str) -> None:
        http = HttpClient()
        progress = _publish(
            http,
            server_url,
            _metadata("resource.request", "requested", progress_done=1),
        )
        assert progress.status_code == 400
        assert "progress" in progress.json()["message"]

        error = _publish(
            http,
            server_url,
            _metadata("resource.request", "requested", error="boom"),
        )
        assert error.status_code == 400
        assert "metadata.error" in error.json()["message"]
        http.close()

    def test_progress_only_on_running_results(self, server_url: str) -> None:
        http = HttpClient()
        resp = _publish(
            http,
            server_url,
            _metadata(
                "resource.result",
                "succeeded",
                result={"ok": True},
                progress_done=1,
            ),
        )
        assert resp.status_code == 400
        assert "progress" in resp.json()["message"]
        http.close()

    def test_progress_values_are_validated(self, server_url: str) -> None:
        http = HttpClient()
        negative = _publish(
            http,
            server_url,
            _metadata(
                "resource.result",
                "running",
                attempt=1,
                manager_job_id="job-1",
                progress_done=-1,
            ),
        )
        assert negative.status_code == 400
        assert "metadata.progress_done" in negative.json()["message"]

        empty_unit = _publish(
            http,
            server_url,
            _metadata(
                "resource.result",
                "running",
                attempt=1,
                manager_job_id="job-1",
                progress_unit="",
            ),
        )
        assert empty_unit.status_code == 400
        assert "metadata.progress_unit" in empty_unit.json()["message"]
        http.close()

    def test_error_only_on_failed_results(self, server_url: str) -> None:
        http = HttpClient()
        succeeded = _publish(
            http,
            server_url,
            _metadata(
                "resource.result",
                "succeeded",
                result={"ok": True},
                error="boom",
            ),
        )
        assert succeeded.status_code == 400
        assert "metadata.error" in succeeded.json()["message"]

        failed = _publish(
            http,
            server_url,
            _metadata("resource.result", "failed", error="worker crashed"),
        )
        assert failed.status_code == 200
        http.close()


class TestResourceEnvelopeHTTPIdentity:
    def test_user_requester_must_match_token(self, mansio_server) -> None:
        url, token_store, bus, _server = mansio_server
        create_project_namespace(bus, "resource", owner="tester")
        bus.create_channel(
            _RESOURCE_CHANNEL,
            "tester",
            visibility="public",
            namespace="project:resource",
        )
        token = token_store.create_token(user_id="tester", label="tester")["token"]
        http = HttpClient(headers={"Authorization": f"Bearer {token}"})

        other = _metadata("resource.request", "requested", requester="other-1")
        denied = _publish(http, url, other)
        assert denied.status_code == 403
        assert "cannot set requester" in denied.json()["message"]

        own = _metadata("resource.request", "requested")
        accepted = _publish(http, url, own)
        assert accepted.status_code == 200
        http.close()
