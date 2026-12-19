"""Tests for MansioClient.check_unread() and CLI check command (#267)."""

from __future__ import annotations

import json
import threading
import time
import urllib.request

import pytest
from conftest import http_create_channel, http_create_namespace
from mansio import MansioServer
from mansio.adapters import HttpAdapter
from mansio.backends import MemoryBackend
from mansio.bus import Bus
from mansio_client import MansioClient
from mansio_client.cli import main as cli_main

_NS = "check-unread"
_GENERAL = f"project:{_NS}/general"
_ALERTS = f"project:{_NS}/alerts"


@pytest.fixture()
def server_url():
    """Start a MansioServer with HttpAdapter, yield URL."""
    bus = Bus(backend=MemoryBackend())
    adapter = HttpAdapter(host="127.0.0.1", port=0, allow_unauthenticated=True)
    server = MansioServer(bus)
    server.add_adapter(adapter)

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    time.sleep(0.3)

    host, port = adapter.address
    url = f"http://{host}:{port}"

    yield url

    server.shutdown()


@pytest.fixture(autouse=True)
def _streams(server_url: str) -> None:
    status, _ = http_create_namespace(server_url, name=_NS, owner="test-agent")
    assert status == 201
    for channel in (_GENERAL, _ALERTS):
        status, _ = http_create_channel(server_url, channel, owner="test-agent")
        assert status == 201
    for user_id in ("sender-agent", "reader-agent"):
        request = urllib.request.Request(
            f"{server_url}/v1/namespaces/project:{_NS}/acl",
            data=json.dumps({"user_id": user_id, "permission": "member"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            assert response.status == 200


class TestCheckUnread:
    def test_empty_server(self, server_url: str) -> None:
        with MansioClient(server_url, "test-agent") as client:
            assert client.check_unread() == {}

    def test_reports_unread_counts(self, server_url: str) -> None:
        with MansioClient(server_url, "sender-agent") as sender:
            sender.channel_send(_GENERAL, "hello")
            sender.channel_send(_GENERAL, "world")
            sender.channel_send(_ALERTS, "beep")

        with MansioClient(server_url, "reader-agent") as reader:
            unread = reader.check_unread()
            assert unread[_GENERAL] == 2
            assert unread[_ALERTS] == 1

    def test_does_not_advance_cursors(self, server_url: str) -> None:
        with MansioClient(server_url, "sender-agent") as sender:
            sender.channel_send(_GENERAL, "msg1")
            sender.channel_send(_GENERAL, "msg2")

        with MansioClient(server_url, "reader-agent") as reader:
            unread1 = reader.check_unread()
            assert unread1[_GENERAL] == 2

            unread2 = reader.check_unread()
            assert unread2[_GENERAL] == 2

            polled = reader.channel_poll(_GENERAL)
            assert len(polled) == 2

    def test_respects_existing_cursors(self, server_url: str) -> None:
        with MansioClient(server_url, "sender-agent") as sender:
            sender.channel_send(_GENERAL, "old msg")

        with MansioClient(server_url, "reader-agent") as reader:
            reader.channel_poll(_GENERAL)

        with MansioClient(server_url, "sender-agent") as sender:
            sender.channel_send(_GENERAL, "new msg")

        with MansioClient(server_url, "reader-agent") as reader:
            unread = reader.check_unread()
            assert unread[_GENERAL] == 1

    def test_excludes_system_channels(self, server_url: str) -> None:
        with MansioClient(server_url, "sender-agent") as sender:
            sender.channel_send(_GENERAL, "visible")

        with MansioClient(server_url, "test-agent") as client:
            unread = client.check_unread()
            assert unread.get(_GENERAL) == 1
            assert not any(ch.startswith("_system:") for ch in unread)


class TestCheckCLI:
    def test_exit_1_when_no_unread(self, server_url: str, capsys) -> None:
        with pytest.raises(SystemExit, match="1"):
            cli_main(["-s", server_url, "-a", "test-agent", "check"])

        captured = capsys.readouterr()
        data = json.loads(captured.out)
        assert data["total_unread"] == 0
        assert data["unread"] == {}

    def test_exit_0_with_unread(self, server_url: str, capsys) -> None:
        with MansioClient(server_url, "sender-agent") as sender:
            sender.channel_send(_GENERAL, "hey")

        cli_main(["-s", server_url, "-a", "reader-agent", "check"])

        captured = capsys.readouterr()
        data = json.loads(captured.out)
        assert data["total_unread"] == 1
        assert data["unread"][_GENERAL] == 1
