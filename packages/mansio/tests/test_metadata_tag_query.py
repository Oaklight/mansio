"""Typed metadata tag filters for query and /v1/query."""

from __future__ import annotations

import sqlite3
import urllib.parse
from typing import cast

import pytest
from conftest import http_create_channel, http_create_namespace
from mansio.backends import MaildirBackend, MemoryBackend, SQLiteBackend
from mansio.bus import Bus

TAG_METADATA = {
    "kind": "task",
    "project": "mansio",
    "task": "01a2",
    "assignee": "alice",
    "reviewer": "bob",
    "schema_version": 1,
}


class _TagQueryChecks:
    """Backend-independent assertions shared by each backend test class."""

    def _make_bus(self) -> Bus:  # pragma: no cover - overridden
        raise NotImplementedError

    def _seed(self, bus: Bus) -> None:
        bus.publish("ch", "alice", "task", "tagged task", metadata=TAG_METADATA)
        bus.publish(
            "ch",
            "alice",
            "task",
            "other project",
            metadata={
                "kind": "status",
                "project": "other",
                "task": "01a3",
                "assignee": "carol",
                "reviewer": "dave",
            },
        )
        bus.publish("ch", "alice", "chat", "untagged")
        bus.publish(
            "ch",
            "alice",
            "status",
            "status only",
            metadata={"kind": "decision", "task": "01a4"},
        )

    def test_each_tag_filter_matches(self) -> None:
        bus = self._make_bus()
        self._seed(bus)
        assert [m.payload for m in bus.query("ch", kind="task")] == ["tagged task"]
        assert [m.payload for m in bus.query("ch", project="mansio")] == ["tagged task"]
        assert [m.payload for m in bus.query("ch", task="01a2")] == ["tagged task"]
        assert [m.payload for m in bus.query("ch", assignee="alice")] == ["tagged task"]
        assert [m.payload for m in bus.query("ch", reviewer="bob")] == ["tagged task"]
        assert [m.payload for m in bus.query("ch", schema_version=1)] == ["tagged task"]

    def test_no_match_returns_empty(self) -> None:
        bus = self._make_bus()
        self._seed(bus)
        assert bus.query("ch", project="missing") == []

    def test_tag_filter_composes_with_msg_type(self) -> None:
        bus = self._make_bus()
        self._seed(bus)
        msgs = bus.query("ch", kind="task", msg_type="chat")
        assert msgs == []

        msgs = bus.query("ch", kind="task", msg_type="task")
        assert [m.payload for m in msgs] == ["tagged task"]

    def test_tag_filter_composes_with_thread_id(self) -> None:
        bus = self._make_bus()
        root = bus.publish("ch", "alice", "task", "root", metadata=TAG_METADATA)
        bus.publish(
            "ch",
            "alice",
            "task",
            "reply",
            metadata=TAG_METADATA,
            parent_id=root,
        )
        bus.publish(
            "ch",
            "alice",
            "task",
            "unrelated",
            metadata=TAG_METADATA,
        )
        msgs = bus.query("ch", thread_id=root, project="mansio")
        assert [m.payload for m in msgs] == ["reply"]


class TestMetadataTagQueryMemory(_TagQueryChecks):
    def _make_bus(self) -> Bus:
        return Bus(backend=MemoryBackend())


class TestMetadataTagQuerySQLite(_TagQueryChecks):
    def _make_bus(self) -> Bus:
        return Bus(backend=SQLiteBackend(":memory:"))

    def test_expression_indexes_exist(self) -> None:
        backend = SQLiteBackend(":memory:")
        bus = Bus(backend=backend)
        self._seed(bus)
        rows = backend._conn.execute("PRAGMA index_list(messages)").fetchall()
        names = {row["name"] for row in rows}
        assert {
            "idx_channel_meta_kind",
            "idx_channel_meta_project",
            "idx_channel_meta_task",
        } <= names

    def test_kind_filter_uses_expression_index(self) -> None:
        backend = SQLiteBackend(":memory:")
        bus = Bus(backend=backend)
        self._seed(bus)
        plan = backend._conn.execute(
            "EXPLAIN QUERY PLAN SELECT * FROM messages "
            "WHERE channel = ? AND json_extract(metadata, '$.kind') = ? ORDER BY id",
            ("ch", "task"),
        ).fetchall()
        detail = " ".join(row["detail"] for row in plan)
        assert "idx_channel_meta_kind" in detail


class _NoJson1:
    def execute(self, *args, **kwargs) -> None:
        raise sqlite3.OperationalError("no such function: json_extract")


class TestSQLiteJSON1Guard:
    def test_missing_json1_fails_fast(self) -> None:
        with pytest.raises(RuntimeError, match="JSON1"):
            SQLiteBackend._require_json1(cast(sqlite3.Connection, _NoJson1()))


class TestMetadataTagQueryMaildir(_TagQueryChecks):
    def _make_bus(self) -> Bus:
        return Bus(backend=MaildirBackend(self._tmp_path))

    @pytest.fixture(autouse=True)
    def _set_tmp_path(self, tmp_path):
        self._tmp_path = tmp_path / "maildir"


class TestMetadataTagQueryHTTP:
    @pytest.fixture()
    def tag_server(self, server_url):
        status, _ = http_create_namespace(server_url, name="tags", owner="alice")
        assert status in (200, 201)
        status, _ = http_create_channel(server_url, "project:tags/main", owner="alice")
        assert status == 201
        return server_url

    def _publish(self, http, server_url, metadata: dict | None) -> None:
        body = {
            "channel": "project:tags/main",
            "sender": "alice",
            "msg_type": "task",
            "payload": "x",
        }
        if metadata is not None:
            body["metadata"] = metadata
        resp = http.post(f"{server_url}/v1/publish", json=body)
        assert resp.status_code == 200, f"publish failed: {resp.status_code} {resp.text}"

    def test_query_passes_tag_filters(self, tag_server) -> None:
        from mansio._vendor.httpclient import Client as HttpClient

        http = HttpClient()
        self._publish(http, tag_server, TAG_METADATA)
        self._publish(
            http,
            tag_server,
            {"kind": "task", "project": "other", "task": "01a2", "schema_version": 1},
        )
        self._publish(http, tag_server, None)

        params = {
            "channel": "project:tags/main",
            "kind": "task",
            "project": "mansio",
            "task": "01a2",
            "assignee": "alice",
            "reviewer": "bob",
            "schema_version": "1",
        }
        resp = http.get(
            f"{tag_server}/v1/query?{urllib.parse.urlencode(params)}",
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["count"] == 1
        assert data["messages"][0]["metadata"]["project"] == "mansio"
        http.close()

    @pytest.mark.parametrize(
        "metadata",
        [
            {"kind": "review", "schema_version": 1, "reviewer": "bob"},
            {"kind": "review", "schema_version": 1, "verdict": "changes"},
            {"kind": "decision", "schema_version": 1},
            {"kind": "resource.request", "schema_version": 1, "status": "requested"},
            {"kind": "resource.result", "schema_version": 1, "job_id": "job-1"},
        ],
    )
    def test_invalid_control_metadata_is_rejected(self, tag_server, metadata) -> None:
        from mansio._vendor.httpclient import Client as HttpClient

        http = HttpClient()
        body = {
            "channel": "project:tags/main",
            "sender": "alice",
            "msg_type": "chat",
            "payload": "x",
            "metadata": metadata,
        }
        resp = http.post(f"{tag_server}/v1/publish", json=body)
        assert resp.status_code == 400
        http.close()

    @pytest.mark.parametrize(
        "params",
        [
            {"kind": "incident"},
            {"schema_version": "0"},
            {"schema_version": "2"},
            {"schema_version": "x"},
        ],
    )
    def test_invalid_tag_filters_are_rejected(self, tag_server, params) -> None:
        from mansio._vendor.httpclient import Client as HttpClient

        http = HttpClient()
        query = {"channel": "project:tags/main", **params}
        resp = http.get(f"{tag_server}/v1/query", params=query)
        assert resp.status_code == 400
        http.close()
