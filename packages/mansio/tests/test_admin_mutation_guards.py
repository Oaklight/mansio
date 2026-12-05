"""Same-origin and token-store guards on mutating admin routes."""

from __future__ import annotations

import pytest
from mansio._vendor.httpclient import Client as HttpClient
from mansio.admin.server import AdminServer
from mansio.backends import MemoryBackend
from mansio.bus import Bus
from mansio.token_store import TokenStore

MUTATIONS = (
    ("post", "/api/login", {}, {}),
    ("post", "/api/logout", {}, {}),
    (
        "patch",
        "/api/config",
        {"values": {"log_level": "INFO"}},
        {"X-Mansio-Admin-Action": "config"},
    ),
    ("post", "/api/users", {"user_id": "agent-a"}, {}),
    ("delete", "/api/users/agent-a", None, {}),
    ("post", "/api/users/agent-a/tokens", {"label": "x"}, {}),
    (
        "post",
        "/api/users/agent-a/deprovision",
        {},
        {"X-Mansio-Admin-Action": "deprovision"},
    ),
    ("post", "/api/tokens", {"user_id": "agent-a"}, {}),
    ("delete", "/api/tokens/abc", None, {}),
    ("post", "/api/tokens/abc/rotate", {}, {}),
    ("post", "/api/prefixes", {"prefix": "dev"}, {}),
    ("delete", "/api/prefixes/dev", None, {}),
    (
        "post",
        "/api/messages",
        {"channel": "general", "msg_type": "chat", "payload": "hi"},
        {},
    ),
)

STORE_MUTATIONS = (
    ("post", "/api/tokens", {"user_id": "agent-a"}),
    ("delete", "/api/tokens/abc", None),
    ("post", "/api/tokens/abc/rotate", {}),
    ("post", "/api/prefixes", {"prefix": "dev"}),
    ("delete", "/api/prefixes/dev", None),
)


@pytest.fixture()
def admin_api(tmp_path):
    bus = Bus(backend=MemoryBackend())
    store = TokenStore(str(tmp_path / "tokens.db"))
    server = AdminServer(bus, port=0, auth_password="secret123", token_store=store)
    info = server.start()
    http = HttpClient()
    try:
        login = http.post(f"{info.url}/api/login", json={"password": "secret123"})
        assert login.status_code == 200
        yield info.url, http
    finally:
        http.close()
        server.stop()
        bus.close()


@pytest.mark.parametrize(("method", "path", "payload", "headers"), MUTATIONS)
def test_mutating_routes_reject_cross_origin(admin_api, method, path, payload, headers) -> None:
    url, http = admin_api
    kwargs = {"headers": {**headers, "Origin": "http://evil.example"}}
    if payload is not None:
        kwargs["json"] = payload
    response = getattr(http, method)(f"{url}{path}", **kwargs)
    assert response.status_code == 403, (method, path, response.status_code)
    assert "Cross-origin" in response.json()["message"], (method, path)


@pytest.mark.parametrize(("method", "path", "payload"), STORE_MUTATIONS)
def test_mutations_report_503_without_token_store(tmp_path, method, path, payload) -> None:
    bus = Bus(backend=MemoryBackend())
    server = AdminServer(bus, port=0, token_store=None)
    info = server.start()
    http = HttpClient()
    try:
        kwargs = {}
        if payload is not None:
            kwargs["json"] = payload
        response = getattr(http, method)(f"{info.url}{path}", **kwargs)
        assert response.status_code == 503, (method, path, response.status_code)
        assert response.json()["error"] == "Service Unavailable"
    finally:
        http.close()
        server.stop()
        bus.close()
