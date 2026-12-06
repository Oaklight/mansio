"""Shared fixtures for mansio integration tests."""

from __future__ import annotations

import threading
import time

import pytest
from mansio import MansioServer
from mansio.adapters import HttpAdapter
from mansio.backends import MemoryBackend
from mansio.bus import Bus
from mansio.token_store import TokenStore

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
