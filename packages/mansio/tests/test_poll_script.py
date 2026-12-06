"""Integration tests for examples/adapters/poll-mansio.sh."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from conftest import create_project_namespace
from mansio import MansioServer
from mansio.adapters import HttpAdapter
from mansio.backends import MemoryBackend
from mansio.bus import Bus

SCRIPT_PATH = Path(__file__).resolve().parents[3] / "examples" / "adapters" / "poll-mansio.sh"
PROJECT_ID = "poll"
POLL_NAMESPACE = "project:poll"
GENERAL = f"{POLL_NAMESPACE}/general"
ALPHA = f"{POLL_NAMESPACE}/alpha"
BETA = f"{POLL_NAMESPACE}/beta"


@pytest.fixture(autouse=True)
def _clear_mansio_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep ambient Mansio settings out of the poll-script subprocesses."""
    for name in tuple(os.environ):
        if name.startswith("MANSIO_"):
            monkeypatch.delenv(name, raising=False)


@pytest.fixture()
def http_server_url():
    bus = Bus(backend=MemoryBackend())
    create_project_namespace(bus, PROJECT_ID, owner="test-agent")
    for channel in (GENERAL, ALPHA, BETA):
        bus.create_channel(
            channel,
            "test-agent",
            visibility="public",
            namespace=POLL_NAMESPACE,
        )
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
    bus.close()


class TestPollScript:
    def test_no_messages_exits_zero(self, http_server_url: str) -> None:
        """Script exits 0 with 'No new messages' when there's nothing to poll."""
        result = subprocess.run(
            ["bash", str(SCRIPT_PATH)],
            capture_output=True,
            text=True,
            env={
                **os.environ,
                "MANSIO_URL": http_server_url,
                "MANSIO_USER_ID": "test-agent",
            },
        )
        assert result.returncode == 0, f"stderr: {result.stderr}"
        output = json.loads(result.stdout.strip())
        ctx = output["hookSpecificOutput"]["additionalContext"]
        assert "No channels found" in ctx or "No new messages" in ctx

    def test_polls_messages(self, http_server_url: str) -> None:
        """Script outputs messages sent to a channel."""
        # Send a message via mansio-client CLI
        send = subprocess.run(
            [
                sys.executable,
                "-m",
                "mansio_client.cli",
                "--server",
                http_server_url,
                "--agent",
                "sender-agent",
                "send",
                "-c",
                GENERAL,
                "hello from test",
            ],
            capture_output=True,
            text=True,
        )
        assert send.returncode == 0, f"send failed: {send.stderr}"

        result = subprocess.run(
            ["bash", str(SCRIPT_PATH)],
            capture_output=True,
            text=True,
            env={
                **os.environ,
                "MANSIO_URL": http_server_url,
                "MANSIO_USER_ID": "poll-agent",
            },
        )
        assert result.returncode == 0, f"stderr: {result.stderr}"
        output = json.loads(result.stdout.strip())
        ctx = output["hookSpecificOutput"]["additionalContext"]
        assert "hello from test" in ctx
        assert "sender-agent" in ctx

    def test_specific_channels(self, http_server_url: str) -> None:
        """MANSIO_CHANNELS limits which channels are polled."""
        # Send to two channels
        for ch in (ALPHA, BETA):
            subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "mansio_client.cli",
                    "--server",
                    http_server_url,
                    "--agent",
                    "sender",
                    "send",
                    "-c",
                    ch,
                    f"msg in {ch}",
                ],
                capture_output=True,
                text=True,
            )

        result = subprocess.run(
            ["bash", str(SCRIPT_PATH)],
            capture_output=True,
            text=True,
            env={
                **os.environ,
                "MANSIO_URL": http_server_url,
                "MANSIO_USER_ID": "poll-agent",
                "MANSIO_CHANNELS": ALPHA,
            },
        )
        assert result.returncode == 0, f"stderr: {result.stderr}"
        output = json.loads(result.stdout.strip())
        ctx = output["hookSpecificOutput"]["additionalContext"]
        assert f"msg in {ALPHA}" in ctx
        assert f"msg in {BETA}" not in ctx

    def test_bad_server_url_fails(self) -> None:
        """Script fails visibly when the server is unreachable."""
        result = subprocess.run(
            ["bash", str(SCRIPT_PATH)],
            capture_output=True,
            text=True,
            env={
                **os.environ,
                "MANSIO_URL": "http://127.0.0.1:1",
                "MANSIO_USER_ID": "test-agent",
            },
        )
        assert result.returncode != 0
