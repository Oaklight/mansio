"""HTTP-level tests for resource envelope metadata validation."""

from __future__ import annotations

import pytest
from mansio._vendor.httpclient import Client as HttpClient


def _metadata(kind: str, status: str, **extra: object) -> dict:
    return {
        "kind": kind,
        "schema_version": 1,
        "job_id": "job-1",
        "status": status,
        **extra,
    }


def _publish(http: HttpClient, url: str, metadata: dict, msg_type: str = "resource"):
    return http.post(
        f"{url}/v1/publish",
        json={
            "channel": "resource-validation",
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
