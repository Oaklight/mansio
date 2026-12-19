"""Namespace endpoints, the namespace mixin, and private-stream addressing."""

from __future__ import annotations

import pytest
from mansio_client import MansioAPIError, MansioClient
from mansio_client.namespaces import _parse_namespace
from mansio_client.transport import HttpTransport
from mansio_core.types import ACLEntry, Namespace


class _FakeResponse:
    def __init__(self, payload: dict, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code
        self.content = b"{}"

    def json(self) -> dict:
        return self._payload


class _FakeHttp:
    def __init__(self, response: _FakeResponse) -> None:
        self.response = response
        self.urls: list[str] = []
        self.deletes: list[str] = []
        self.posts: list[tuple[str, dict]] = []

    def get(self, url: str) -> _FakeResponse:
        self.urls.append(url)
        return self.response

    def post(self, url: str, json: dict | None = None) -> _FakeResponse:
        self.posts.append((url, dict(json or {})))
        return self.response

    def delete(self, url: str) -> _FakeResponse:
        self.deletes.append(url)
        return self.response

    def close(self) -> None:
        pass


def _transport(response: _FakeResponse) -> HttpTransport:
    transport = HttpTransport("http://example.invalid", user_id="alice")
    real_http = transport._http
    transport._http = _FakeHttp(response)
    real_http.close()
    return transport


def _namespace_doc(
    name: str = "mansio",
    template: str = "project",
    owner: str | None = "alice",
    account_id: str | None = "acct",
) -> dict:
    return {
        "name": name,
        "template": template,
        "owner": owner,
        "account_id": account_id,
        "created_at": "2026-01-01T00:00:00Z",
        "allowed_types": ["log", "queue"],
        "default_streams": ["coordination", "tasks", "reviews", "decisions"],
    }


def _acl_doc(namespace: str = "mansio") -> dict:
    return {
        "channel": namespace,
        "user_id": "bob",
        "permission": "member",
        "granted_at": "2026-01-01T00:00:00Z",
        "granted_by": "alice",
    }


class TestTransportNamespaces:
    def test_create_posts_template_and_name(self) -> None:
        transport = _transport(_FakeResponse({"namespace": _namespace_doc()}))
        try:
            document = transport.namespace_create("mansio", "project")
        finally:
            transport.close()
        assert document["name"] == "mansio"
        assert transport._http.posts == [
            ("http://example.invalid/v1/namespaces", {"template": "project", "name": "mansio"})
        ]

    def test_create_omits_an_absent_name(self) -> None:
        transport = _transport(_FakeResponse({"namespace": _namespace_doc("self:alice", "self")}))
        try:
            transport.namespace_create(template="self")
        finally:
            transport.close()
        assert transport._http.posts == [
            ("http://example.invalid/v1/namespaces", {"template": "self"})
        ]

    def test_list_filters_by_template(self) -> None:
        transport = _transport(_FakeResponse({"namespaces": [_namespace_doc()]}))
        try:
            rows = transport.namespace_list("project")
        finally:
            transport.close()
        assert rows == [_namespace_doc()]
        assert transport._http.urls == ["http://example.invalid/v1/namespaces?template=project"]

    def test_list_without_template_has_no_query(self) -> None:
        transport = _transport(_FakeResponse({"namespaces": []}))
        try:
            transport.namespace_list()
        finally:
            transport.close()
        assert transport._http.urls == ["http://example.invalid/v1/namespaces"]

    def test_get_quotes_the_name(self) -> None:
        transport = _transport(_FakeResponse({"namespace": _namespace_doc("self:alice", "self")}))
        try:
            transport.namespace_get("self:alice")
        finally:
            transport.close()
        assert transport._http.urls == ["http://example.invalid/v1/namespaces/self%3Aalice"]

    def test_get_surfaces_404(self) -> None:
        transport = _transport(
            _FakeResponse(
                {"error": "Not Found", "message": "Namespace 'mansio' not found"},
                status_code=404,
            )
        )
        try:
            with pytest.raises(MansioAPIError) as exc:
                transport.namespace_get("mansio")
        finally:
            transport.close()
        assert exc.value.status_code == 404

    def test_delete_returns_the_server_flag(self) -> None:
        transport = _transport(_FakeResponse({"deleted": True, "namespace": "mansio"}))
        try:
            assert transport.namespace_delete("mansio") is True
        finally:
            transport.close()
        assert transport._http.deletes == ["http://example.invalid/v1/namespaces/mansio"]

    def test_acl_get_parses_entries(self) -> None:
        transport = _transport(_FakeResponse({"acl": [_acl_doc()]}))
        try:
            entries = transport.namespace_acl_get("mansio")
        finally:
            transport.close()
        assert entries == [
            ACLEntry(
                channel="mansio",
                user_id="bob",
                permission="member",
                granted_at="2026-01-01T00:00:00Z",
                granted_by="alice",
            )
        ]

    def test_acl_add_posts_the_entry(self) -> None:
        transport = _transport(_FakeResponse({"status": "ok", "entry": _acl_doc()}))
        try:
            entry = transport.namespace_acl_add("mansio", "bob", "member")
        finally:
            transport.close()
        assert entry.user_id == "bob"
        assert entry.permission == "member"
        assert transport._http.posts == [
            (
                "http://example.invalid/v1/namespaces/mansio/acl",
                {"user_id": "bob", "permission": "member"},
            )
        ]

    def test_acl_remove_quotes_the_user(self) -> None:
        transport = _transport(_FakeResponse({"status": "ok"}))
        try:
            assert transport.namespace_acl_remove("mansio", "bob@example") is True
        finally:
            transport.close()
        assert transport._http.deletes == [
            "http://example.invalid/v1/namespaces/mansio/acl/bob%40example"
        ]


class _FakeServer:
    """Raw-document namespace transport plus publish/query recording."""

    def __init__(self) -> None:
        self.created: list[dict] = []
        self.published: list[dict] = []
        self.queried: list[str] = []
        self.acl: list[ACLEntry] = []

    def namespace_create(self, name: str | None = None, template: str = "project") -> dict:
        self.created.append({"name": name, "template": template})
        resolved = name or ("self:alice" if template == "self" else "tenant:acct")
        return _namespace_doc(resolved, template)

    def namespace_list(self, template: str | None = None) -> list[dict]:
        return [_namespace_doc()]

    def namespace_get(self, name: str) -> dict:
        return _namespace_doc(name)

    def namespace_delete(self, name: str) -> bool:
        return True

    def namespace_acl_get(self, name: str) -> list[ACLEntry]:
        return self.acl

    def namespace_acl_add(self, name: str, user_id: str, permission: str = "read") -> ACLEntry:
        return ACLEntry(channel=name, user_id=user_id, permission=permission)

    def namespace_acl_remove(self, name: str, user_id: str) -> bool:
        return True

    def publish(
        self,
        channel: str,
        sender: str,
        msg_type: str,
        payload: str,
        metadata: dict | None = None,
        *,
        parent_id: str | None = None,
        intent: str | None = None,
    ) -> str:
        self.published.append({"channel": channel, "msg_type": msg_type, "metadata": metadata})
        return "m1"

    def query(self, channel: str, **kwargs) -> list:
        self.queried.append(channel)
        return []


def _client(server: _FakeServer) -> MansioClient:
    client = MansioClient.__new__(MansioClient)
    client._user_id = "alice"
    client._transport = server
    return client


class TestNamespaceMixin:
    def test_create_returns_a_namespace(self) -> None:
        server = _FakeServer()
        namespace = _client(server).namespace_create("mansio")
        assert namespace == Namespace(
            name="mansio",
            template="project",
            owner="alice",
            account_id="acct",
            created_at="2026-01-01T00:00:00Z",
        )
        assert server.created == [{"name": "mansio", "template": "project"}]

    def test_list_parses_documents(self) -> None:
        assert _client(_FakeServer()).namespace_list("project")[0].name == "mansio"

    def test_acl_add_delegates(self) -> None:
        entry = _client(_FakeServer()).namespace_acl_add("mansio", "bob", "member")
        assert entry == ACLEntry(channel="mansio", user_id="bob", permission="member")

    def test_self_namespace_is_created_once(self) -> None:
        server = _FakeServer()
        client = _client(server)
        assert client._self_stream("notebook") == "self:alice/notebook"
        assert client._self_stream("memory") == "self:alice/memory"
        assert server.created == [{"name": None, "template": "self"}]

    def test_parse_namespace_uses_the_wire_shape(self) -> None:
        namespace = _parse_namespace(_namespace_doc())
        assert namespace.template == "project"
        assert namespace.allowed_types == ("log", "queue")


class TestPrivateStreamAddressing:
    def test_note_write_targets_the_self_notebook(self) -> None:
        server = _FakeServer()
        assert _client(server).note_write("remember this") == "m1"
        assert server.published[0]["channel"] == "self:alice/notebook"
        assert server.published[0]["msg_type"] == "note"

    def test_note_read_targets_the_self_notebook(self) -> None:
        server = _FakeServer()
        _client(server).note_read()
        assert server.queried == ["self:alice/notebook"]

    def test_thought_read_targets_the_self_notebook(self) -> None:
        server = _FakeServer()
        _client(server).thought_read()
        assert server.queried == ["self:alice/notebook"]

    def test_memory_store_targets_the_self_memory(self) -> None:
        server = _FakeServer()
        _client(server).memory_store("a fact")
        assert server.published[0]["channel"] == "self:alice/memory"
        assert server.published[0]["msg_type"] == "memory"

    def test_memory_recall_targets_the_self_memory(self) -> None:
        server = _FakeServer()
        _client(server).memory_recall("fact")
        assert server.queried == ["self:alice/memory"]
