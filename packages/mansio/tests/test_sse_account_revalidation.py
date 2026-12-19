"""SSE connections must stop when their account is disabled or token revoked."""

from __future__ import annotations

import contextlib
import http.client
import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from mansio import MansioServer
from mansio._vendor.sse import SSEClient
from mansio.adapters import HttpAdapter
from mansio.adapters.routes import sse as sse_routes
from mansio.backends import MemoryBackend
from mansio.bus import Bus
from mansio.token_store import TokenStore


class _Collector:
    """Read one authenticated SSE stream and record message payloads."""

    def __init__(self, url: str, token: str) -> None:
        self.payloads: list[str] = []
        self.errors: list[BaseException] = []
        self._lock = threading.Lock()
        self._client = SSEClient(
            f"{url}/v1/subscribe?channel=revalidate",
            headers={"Authorization": f"Bearer {token}"},
            timeout=5,
            max_retries=0,
        )
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def _run(self) -> None:
        try:
            for event in self._client:
                if event.event == "warning":
                    continue
                document = json.loads(event.data)
                payload = document["message"]["payload"]
                with self._lock:
                    self.payloads.append(payload)
        except BaseException as exc:  # noqa: BLE001 - surfaced by wait_closed assertions
            self.errors.append(exc)
        finally:
            self._client.close()

    def snapshot(self) -> list[str]:
        with self._lock:
            return list(self.payloads)

    def wait_for_payload(self, payload: str, timeout: float = 3.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if payload in self.snapshot():
                return True
            time.sleep(0.01)
        return False

    def wait_closed(self, timeout: float = 3.0) -> bool:
        self._thread.join(timeout)
        return not self._thread.is_alive()

    def stop(self) -> None:
        self._client.stop()


@contextlib.contextmanager
def _authenticated_server(tmp_path: Path) -> Any:
    store = TokenStore(str(tmp_path / "tokens.db"))
    entry = store.create_token("agent-1", label="stream", account_id="acme")
    bus = Bus(backend=MemoryBackend())
    adapter = HttpAdapter(host="127.0.0.1", port=0, token_store=store)
    server = MansioServer(bus)
    server.add_adapter(adapter)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    time.sleep(0.3)
    host, port = adapter.address
    try:
        yield f"http://{host}:{port}", store, entry, bus
    finally:
        server.shutdown()
        bus.close()


def _wait_for_subscription(bus: Bus, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if any(bus.subscription_counts().values()):
            return
        time.sleep(0.01)
    raise AssertionError("SSE subscription was never established")


def _subscribe(url: str, token: str, bus: Bus) -> _Collector:
    collector = _Collector(url, token)
    collector.start()
    _wait_for_subscription(bus)
    return collector


def _subscribe_status(url: str, token: str, timeout: float = 3.0) -> int:
    """Open a fresh subscription and return the auth status, never streaming.

    Only used after the live connection should be refused, so the server
    answers with a complete 401/403 document instead of an SSE body.
    """
    parts = urlsplit(url)
    connection = http.client.HTTPConnection(parts.hostname, parts.port, timeout=timeout)
    try:
        connection.request(
            "GET",
            "/v1/subscribe?channel=revalidate",
            headers={"Authorization": f"Bearer {token}"},
        )
        return connection.getresponse().status
    finally:
        connection.close()


def test_open_stream_does_not_deliver_after_account_disable(tmp_path: Path) -> None:
    with _authenticated_server(tmp_path) as (url, store, entry, bus):
        collector = _subscribe(url, entry["token"], bus)
        try:
            bus.publish("revalidate", "other", "chat", "before-disable")
            assert collector.wait_for_payload("before-disable")

            store.set_account_state("acme", "disabled", actor="test")
            bus.publish("revalidate", "other", "chat", "after-disable")

            assert collector.wait_closed(), "disabled SSE stream stayed open"
            assert collector.snapshot() == ["before-disable"]
            assert _subscribe_status(url, entry["token"]) == 403
        finally:
            collector.stop()


def test_open_stream_does_not_deliver_after_token_rotate(tmp_path: Path) -> None:
    with _authenticated_server(tmp_path) as (url, store, entry, bus):
        collector = _subscribe(url, entry["token"], bus)
        try:
            bus.publish("revalidate", "other", "chat", "before-rotate")
            assert collector.wait_for_payload("before-rotate")

            rotated = store.rotate_token(entry["id"])
            assert rotated is not None
            old_token = entry["token"]
            bus.publish("revalidate", "other", "chat", "after-rotate")

            assert collector.wait_closed(), "rotated SSE stream stayed open"
            assert collector.snapshot() == ["before-rotate"]
            assert _subscribe_status(url, old_token) == 401
        finally:
            collector.stop()


def test_non_operation_token_store_error_closes_stream(tmp_path: Path, monkeypatch) -> None:
    with _authenticated_server(tmp_path) as (url, store, entry, bus):
        collector = _subscribe(url, entry["token"], bus)
        try:

            def _fail(*_args: Any, **_kwargs: Any) -> None:
                raise sqlite3.OperationalError("database is locked")

            monkeypatch.setattr(store, "validate_token_id", _fail)
            bus.publish("revalidate", "other", "chat", "after-store-error")

            assert collector.wait_closed(), "token-store failure left the stream open"
            assert collector.snapshot() == []
        finally:
            collector.stop()


def test_open_stream_does_not_deliver_after_token_revoke(tmp_path: Path) -> None:
    with _authenticated_server(tmp_path) as (url, store, entry, bus):
        collector = _subscribe(url, entry["token"], bus)
        try:
            bus.publish("revalidate", "other", "chat", "before-revoke")
            assert collector.wait_for_payload("before-revoke")

            store.delete_user("agent-1")
            bus.publish("revalidate", "other", "chat", "after-revoke")

            assert collector.wait_closed(), "revoked SSE stream stayed open"
            assert collector.snapshot() == ["before-revoke"]
            assert _subscribe_status(url, entry["token"]) in (401, 403)
        finally:
            collector.stop()


def test_idle_stream_closes_after_disable_without_a_new_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sse_routes, "_SSE_KEEPALIVE_SECONDS", 0.2)
    with _authenticated_server(tmp_path) as (url, store, entry, bus):
        collector = _subscribe(url, entry["token"], bus)
        try:
            bus.publish("revalidate", "other", "chat", "before-idle-disable")
            assert collector.wait_for_payload("before-idle-disable")

            store.set_account_state("acme", "disabled", actor="test")

            assert collector.wait_closed(), "idle disabled stream stayed open"
            assert collector.snapshot() == ["before-idle-disable"]
        finally:
            collector.stop()


def test_active_account_keeps_receiving(tmp_path: Path) -> None:
    with _authenticated_server(tmp_path) as (url, _store, entry, bus):
        collector = _subscribe(url, entry["token"], bus)
        try:
            bus.publish("revalidate", "other", "chat", "still-active")
            assert collector.wait_for_payload("still-active")
        finally:
            collector.stop()
