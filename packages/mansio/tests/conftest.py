"""Shared fixtures for mansio integration tests."""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request

import pytest
from mansio import MansioServer
from mansio.adapters import HttpAdapter
from mansio.backends import MemoryBackend
from mansio.bus import Bus
from mansio.token_store import TokenStore
from mansio_core.types import Namespace, project_namespace_name

TEST_TIMESTAMP = "2026-01-01T00:00:00+00:00"

_SESSION_ENV = (
    "MANSIO_SESSION_ID",
    "CLAUDE_CODE_SESSION_ID",
    "CODEX_SESSION_ID",
    "CODEX_THREAD_ID",
)


@pytest.fixture(autouse=True)
def _no_ambient_session(monkeypatch):
    """Keep the host agent's session out of the test suite.

    ``MansioClient`` derives a session from these variables when none is
    passed.  A developer running the suite inside Claude Code or Codex
    would otherwise get different subscription and presence behavior than CI.
    Tests that exercise resolution set the variables themselves.
    """
    for name in _SESSION_ENV:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture()
def mansio_server(tmp_path):
    """Start a mansio server with HTTP adapter, yield (url, token_store, bus, server)."""
    db_path = str(tmp_path / "test-tokens.db")
    token_store = TokenStore(db_path)
    bus = Bus(backend=MemoryBackend())
    adapter = HttpAdapter(host="127.0.0.1", port=0, token_store=token_store)
    server = MansioServer(bus)
    server.add_adapter(adapter)

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    time.sleep(0.3)

    host, port = adapter.address
    url = f"http://{host}:{port}"

    yield url, token_store, bus, server

    server.shutdown()
    bus.close()


@pytest.fixture()
def server_url(tmp_path):
    """Start a mansio server without token auth, yield URL."""
    bus = Bus(backend=MemoryBackend())
    adapter = HttpAdapter(host="127.0.0.1", port=0, allow_unauthenticated=True)
    server = MansioServer(bus)
    server.add_adapter(adapter)

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    time.sleep(0.3)

    host, port = adapter.address
    yield f"http://{host}:{port}"

    server.shutdown()
    bus.close()


def make_client(url: str, token_store: TokenStore, user_id: str = "test-agent"):
    """Create a mansio_client.MansioClient with a fresh token."""
    from mansio_client import MansioClient

    entry = token_store.create_token(user_id=user_id, label=f"{user_id} test token")
    return MansioClient(url, user_id, token=entry["token"])


def create_project_namespace(bus: Bus, name: str = "test", owner: str = "test-agent") -> Namespace:
    """Create (or return) a project namespace from a bare project id."""
    canonical = project_namespace_name(name)
    existing = bus.get_namespace(canonical)
    if existing is not None:
        return existing
    namespace = Namespace(
        name=canonical,
        template="project",
        owner=owner,
        account_id=None,
        created_at=TEST_TIMESTAMP,
    )
    bus.create_namespace(namespace)
    return namespace


def create_tenant_namespace(bus: Bus, account_id: str, owner: str | None = None) -> Namespace:
    """Create (or return) the tenant namespace for *account_id*."""
    name = f"tenant:{account_id}"
    existing = bus.get_namespace(name)
    if existing is not None:
        return existing
    namespace = Namespace(
        name=name,
        template="tenant",
        owner=owner,
        account_id=account_id,
        created_at=TEST_TIMESTAMP,
    )
    bus.create_namespace(namespace)
    return namespace


def create_self_namespace(bus: Bus, user_id: str) -> Namespace:
    """Create (or return) *user_id*'s private ``self:`` namespace."""
    name = f"self:{user_id}"
    existing = bus.get_namespace(name)
    if existing is not None:
        return existing
    namespace = Namespace(
        name=name,
        template="self",
        owner=user_id,
        account_id=None,
        created_at=TEST_TIMESTAMP,
    )
    bus.create_namespace(namespace)
    return namespace


def namespace_stream(namespace: str, stream: str) -> str:
    """Return the canonical ``<namespace>/<stream>`` channel name."""
    return f"{namespace}/{stream}"


def http_create_channel(
    url: str,
    name: str,
    token: str | None = None,
    *,
    owner: str | None = None,
    visibility: str = "public",
    stream_type: str = "log",
) -> tuple[int, dict]:
    """Create a channel over HTTP and return ``(status, body)``."""
    body: dict[str, object] = {"name": name, "visibility": visibility, "type": stream_type}
    if owner is not None:
        body["owner"] = owner
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(
        f"{url}/v1/channels",
        data=json.dumps(body).encode(),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode() or "{}")


def http_create_namespace(
    url: str,
    token: str | None = None,
    *,
    template: str = "project",
    name: str | None = None,
    owner: str | None = None,
) -> tuple[int, dict]:
    """Create a namespace over HTTP and return ``(status, body)``.

    ``name`` stays the bare project id on the wire; the server answers with
    the canonical ``project:<name>`` namespace.
    """
    body: dict[str, object] = {"template": template}
    if name is not None:
        body["name"] = name
    if owner is not None:
        body["owner"] = owner
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(
        f"{url}/v1/namespaces",
        data=json.dumps(body).encode(),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            status, payload = response.status, json.loads(response.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode() or "{}")
    if status == 201 and template == "project" and name is not None:
        canonical = project_namespace_name(name)
        returned = payload.get("namespace", {}).get("name")
        if returned != canonical:
            raise AssertionError(
                f"project namespace {name!r} returned {returned!r}, expected {canonical!r}"
            )
    return status, payload
