"""Real-process agent-to-agent smoke and conformance suite.

Starts ``mansio serve`` with SQLite persistence and the admin panel, registers
agents through the admin API, and drives the current HTTP, MCP, CLI and watcher
surfaces from independent identities.

Covers registration and discovery, identity and ACL, namespaced messaging and
queue acknowledgement, subscription consumption versus inspection, wake and
idle/resume, failure/retry after lease expiry and server restart, and session
continuity.

Run directly with::

    python -m pytest packages/mansio/tests/test_e2e_agent_processes.py -v
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any

import pytest
from _mcp_child import McpChild
from mansio._vendor.httpclient import Client as HttpClient
from mansio_client import MansioAPIError, MansioClient

A_ID = "claude-e2e-1"
B_ID = "codex-e2e-2"
C_ID = "guest-e2e-3"
D_ID = "idle-e2e-4"
PROJECT = "e2e"
NAMESPACE = f"project:{PROJECT}"
COORDINATION = f"{NAMESPACE}/coordination"
TASKS = f"{NAMESPACE}/tasks"
PROJECT_STREAMS = {
    f"{NAMESPACE}/coordination",
    f"{NAMESPACE}/tasks",
    f"{NAMESPACE}/reviews",
    f"{NAMESPACE}/decisions",
}
WATCH_SESSION = "watch-session-1"
RESTART_SESSION = "restart-session-1"

_SESSION_ENV = (
    "MANSIO_SESSION_ID",
    "CLAUDE_CODE_SESSION_ID",
    "CODEX_SESSION_ID",
    "CODEX_THREAD_ID",
)


def _free_ports(count: int) -> list[int]:
    """Reserve and release *count* distinct loopback ports."""
    sockets: list[socket.socket] = []
    try:
        for _ in range(count):
            sock = socket.socket()
            sock.bind(("127.0.0.1", 0))
            sockets.append(sock)
        return [sock.getsockname()[1] for sock in sockets]
    finally:
        for sock in sockets:
            sock.close()


def _get_json(url: str, timeout: float = 1.0) -> tuple[int, dict[str, Any]]:
    """GET *url* and return status and parsed JSON (empty object on no body)."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            raw = response.read().decode() or "{}"
            return response.status, json.loads(raw)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode() or "{}"
        return exc.code, json.loads(raw)


class LiveServer:
    """A real ``mansio serve`` subprocess with SQLite and an admin session."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.db_path = tmp_path / "mansio.db"
        self.settings_path = tmp_path / "settings.json"
        self.log_path = tmp_path / "server.log"
        self.password = f"e2e-{uuid.uuid4().hex}"
        self.http_port, self.admin_port = _free_ports(2)
        self.url = f"http://127.0.0.1:{self.http_port}"
        self.admin_url = f"http://127.0.0.1:{self.admin_port}"
        self.process: subprocess.Popen[str] | None = None

    def _argv(self) -> list[str]:
        return [
            sys.executable,
            "-m",
            "mansio.cli",
            "serve",
            "--db",
            str(self.db_path),
            "--http",
            f"127.0.0.1:{self.http_port}",
            "--host",
            "127.0.0.1",
            "--admin-port",
            str(self.admin_port),
            "--admin-password",
            self.password,
            "--settings-file",
            str(self.settings_path),
            "--log-level",
            "WARNING",
        ]

    def start(self) -> None:
        """Start the server and wait until both HTTP and admin surfaces answer."""
        deadline = time.monotonic() + 20.0
        last_error = ""
        while time.monotonic() < deadline:
            with open(self.log_path, "a", encoding="utf-8") as log:
                self.process = subprocess.Popen(
                    self._argv(),
                    cwd=self.tmp_path,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    text=True,
                )
            try:
                self._wait_ready(deadline)
                return
            except RuntimeError as exc:
                last_error = str(exc)
                self._terminate()
                time.sleep(0.2)
        pytest.fail(f"mansio serve did not become ready: {last_error}\n{self.log_tail()}")

    def _wait_ready(self, deadline: float) -> None:
        assert self.process is not None
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise RuntimeError(
                    f"serve exited with {self.process.returncode}\n{self.log_tail()}"
                )
            try:
                _get_json(f"{self.url}/health", timeout=1.0)
                _get_json(f"{self.admin_url}/api/auth-check", timeout=1.0)
                return
            except (OSError, ValueError, urllib.error.URLError):
                time.sleep(0.1)
        raise RuntimeError("timed out waiting for /health and /api/auth-check")

    def _terminate(self) -> None:
        process, self.process = self.process, None
        if process is None:
            return
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)

    def stop(self) -> None:
        """Terminate the server and wait for its ports to be released."""
        self._terminate()

    def restart(self) -> None:
        """Stop and start again on the same database, ports and admin password."""
        self.stop()
        self.start()

    def log_tail(self, limit: int = 4000) -> str:
        """Return the tail of the server log for failure diagnostics."""
        try:
            text = self.log_path.read_text(encoding="utf-8")
        except OSError:
            return ""
        return text[-limit:]


@pytest.fixture()
def live_server(tmp_path: Path) -> Any:
    """Yield a running real server and always clean it up."""
    server = LiveServer(tmp_path)
    server.start()
    try:
        yield server
    finally:
        server.stop()


class AdminSession:
    """Logged-in admin client for ``/api/login`` and ``/api/users``."""

    def __init__(self, server: LiveServer) -> None:
        self.url = server.admin_url
        self.http = HttpClient()
        response = self.http.post(f"{self.url}/api/login", json={"password": server.password})
        assert response.status_code == 200, response.text
        assert response.json()["user"]["username"] == "root"

    def register(self, user_id: str) -> tuple[int, dict[str, Any]]:
        response = self.http.post(
            f"{self.url}/api/users",
            json={"user_id": user_id, "label": f"{user_id} e2e"},
        )
        return response.status_code, response.json()

    def close(self) -> None:
        self.http.close()


def _register_agents(server: LiveServer, *user_ids: str) -> dict[str, str]:
    """Register *user_ids* through the admin API and return their tokens."""
    admin = AdminSession(server)
    tokens: dict[str, str] = {}
    try:
        for user_id in user_ids:
            status, body = admin.register(user_id)
            assert status == 201, body
            assert body["user_id"] == user_id
            tokens[user_id] = body["token"]["token"]
    finally:
        admin.close()
    return tokens


def _client(
    server: LiveServer,
    user_id: str,
    token: str,
    *,
    session_id: str | None = None,
    announce: bool = False,
) -> MansioClient:
    """Build a client with explicit session behavior, ignoring host env."""
    return MansioClient(
        server.url,
        user_id,
        token=token,
        session_id=session_id,
        derive_session_id=False,
        announce=announce,
    )


def _prepare_project(server: LiveServer, tokens: dict[str, str]) -> None:
    """Create the project namespace as A and grant B member access."""
    owner = _client(server, A_ID, tokens[A_ID])
    try:
        namespace = owner.namespace_create(PROJECT)
        assert namespace.name == NAMESPACE
        assert owner.namespace_get(NAMESPACE).owner == A_ID
        streams = set(owner.channel_list())
        assert streams >= PROJECT_STREAMS, streams
        owner.namespace_acl_add(NAMESPACE, B_ID, "member")
    finally:
        owner.close()


def test_registration_discovery_namespace_and_acl(live_server: LiveServer) -> None:
    """Admin registration, offline registry lookup, presence, namespaces and ACL."""
    server = live_server
    admin = AdminSession(server)
    try:
        tokens: dict[str, str] = {}
        for user_id in (A_ID, B_ID, C_ID, D_ID):
            status, body = admin.register(user_id)
            assert status == 201, body
            tokens[user_id] = body["token"]["token"]

        status, body = admin.register(A_ID)
        assert status == 409, body
    finally:
        admin.close()

    a = _client(server, A_ID, tokens[A_ID])
    b = _client(server, B_ID, tokens[B_ID])
    c = _client(server, C_ID, tokens[C_ID])
    try:
        assert a.registry_lookup(A_ID) is True
        assert a.registry_lookup(B_ID) is True
        assert a.registry_lookup(C_ID) is True
        assert a.registry_lookup("ghost-e2e-9") is False

        assert not (PROJECT_STREAMS & set(a.channel_list()))
        namespace = a.namespace_create(PROJECT)
        assert namespace.name == NAMESPACE
        assert set(a.channel_list()) >= PROJECT_STREAMS
        assert PROJECT_STREAMS.isdisjoint(b.channel_list())
        assert b.namespace_list() == []
        assert PROJECT_STREAMS.isdisjoint(c.channel_list())

        # Any authenticated request records activity presence, so C is already
        # in the roster after its list calls above; D has never made a request.
        a.heartbeat()
        b.heartbeat()
        roster = {presence.user_id for presence in a.users()}
        assert {A_ID, B_ID, C_ID} <= roster
        assert D_ID not in roster
        c.heartbeat()
        assert C_ID in {presence.user_id for presence in a.users()}

        a.namespace_acl_add(NAMESPACE, B_ID, "member")
        assert set(b.channel_list()) >= PROJECT_STREAMS
        assert {item.name for item in b.namespace_list()} == {NAMESPACE}
        assert PROJECT_STREAMS.isdisjoint(c.channel_list())

        b.channel_send(COORDINATION, "hello from codex")
        with pytest.raises(MansioAPIError) as denied_read:
            c.channel_read(COORDINATION, include_own=True)
        assert denied_read.value.status_code == 403
        with pytest.raises(MansioAPIError) as denied_send:
            c.channel_send(COORDINATION, "not allowed")
        assert denied_send.value.status_code == 403

        spoof = HttpClient(headers={"Authorization": f"Bearer {tokens[A_ID]}"})
        try:
            response = spoof.post(
                f"{server.url}/v1/publish",
                json={
                    "channel": COORDINATION,
                    "sender": B_ID,
                    "msg_type": "chat",
                    "payload": "spoofed sender",
                },
            )
        finally:
            spoof.close()
        assert response.status_code == 403, response.text
    finally:
        a.close()
        b.close()
        c.close()


def test_mcp_agents_send_receive_and_queue_ack(live_server: LiveServer) -> None:
    """Two independent MCP processes discover, message and acknowledge a task."""
    server = live_server
    tokens = _register_agents(server, A_ID, B_ID)
    _prepare_project(server, tokens)

    a = McpChild(server.url, A_ID, tokens[A_ID])
    b = McpChild(server.url, B_ID, tokens[B_ID])
    try:
        a.initialize()
        b.initialize()

        assert COORDINATION in a.call_json("mansio_channels", {})
        sent = a.call_json("mansio_send", {"channel": COORDINATION, "content": "ping-from-claude"})
        assert set(sent) == {"message_id"}
        read = b.call_json("mansio_read", {"channel": COORDINATION})
        assert any(
            message["id"] == sent["message_id"]
            and message["sender"] == A_ID
            and message["payload"] == "ping-from-claude"
            for message in read
        ), read

        assert a.call_json("mansio_heartbeat", {}) == {"status": "ok"}
        assert b.call_json("mansio_heartbeat", {}) == {"status": "ok"}
        agents = {agent["user_id"] for agent in a.call_json("mansio_agents", {})}
        assert {A_ID, B_ID} <= agents

        published = a.call_json(
            "mansio_queue_publish", {"channel": TASKS, "content": "do-the-thing"}
        )
        claimed = b.call_json("mansio_queue_claim", {"channel": TASKS, "lease_seconds": 30})
        assert claimed is not None, claimed
        assert claimed["message"]["id"] == published["message_id"]
        assert claimed["status"] == "claimed"
        assert claimed["claimed_by"] == B_ID

        acked = b.call_json("mansio_queue_ack", {"message_id": published["message_id"]})
        assert acked is not None, acked
        assert acked["status"] == "completed"
        assert acked["message"]["id"] == published["message_id"]

        status = a.call_json("mansio_queue_status", {"message_id": published["message_id"]})
        assert status is not None, status
        assert status["status"] == "completed"
        assert status["claimed_by"] == B_ID
        assert status.get("acked_at"), status
    finally:
        a.close()
        b.close()


def test_subscriptions_vs_inspection_and_session_continuity(
    live_server: LiveServer,
) -> None:
    """Inspection never consumes; poll cursors persist per user and session."""
    server = live_server
    tokens = _register_agents(server, A_ID, B_ID)
    _prepare_project(server, tokens)

    sender = _client(server, A_ID, tokens[A_ID])
    first = _client(server, B_ID, tokens[B_ID], session_id=RESTART_SESSION)
    try:
        sender.channel_send(COORDINATION, "one")
        sender.channel_send(COORDINATION, "two")

        inspected = first.channel_read(COORDINATION, include_own=True)
        assert [message.payload for message in inspected] == ["one", "two"]
        assert first.check_unread(include_own=True) == {COORDINATION: 2}

        polled = first.channel_poll(COORDINATION)
        assert [message.payload for message in polled] == ["one", "two"]
        assert first.channel_poll(COORDINATION) == []
        assert [message.payload for message in first.channel_read(COORDINATION)] == [
            "one",
            "two",
        ]
        assert first.check_unread() == {}
    finally:
        first.close()

    resumed = _client(server, B_ID, tokens[B_ID], session_id=RESTART_SESSION)
    other_session = _client(server, B_ID, tokens[B_ID], session_id="other-session-2")
    target_session = _client(server, B_ID, tokens[B_ID], session_id="target-session-3")
    try:
        assert resumed.channel_poll(COORDINATION) == []
        assert [message.payload for message in resumed.channel_read(COORDINATION)] == [
            "one",
            "two",
        ]
        assert [message.payload for message in other_session.channel_poll(COORDINATION)] == [
            "one",
            "two",
        ]

        sender.dm_send(B_ID, "directed payload", session_id="target-session-3")
        directed = target_session.dm_read(A_ID, directed=True)
        assert [message.payload for message in directed] == ["directed payload"]
        directed_channel = f"dm:{A_ID}:{B_ID}:target-session-3"
        for wrong_session in (resumed, other_session):
            assert wrong_session.dm_read(A_ID, directed=True) == []
            with pytest.raises(MansioAPIError) as denied:
                wrong_session.channel_read(directed_channel)
            assert denied.value.status_code == 403
    finally:
        sender.close()
        resumed.close()
        other_session.close()
        target_session.close()


def _watch_env(server: LiveServer, user_id: str, token: str, tmp_path: Path) -> dict[str, str]:
    env = dict(os.environ)
    for name in _SESSION_ENV:
        env.pop(name, None)
    env.pop("MANSIO_CHANNELS", None)
    env.update(
        {
            "MANSIO_URL": server.url,
            "MANSIO_USER_ID": user_id,
            "MANSIO_TOKEN": token,
            "HOME": str(tmp_path / "home"),
            "XDG_STATE_HOME": str(tmp_path / "state"),
            "MANSIO_WATCH_LOCK_DIR": str(tmp_path / "locks"),
            "MANSIO_CODEX_STATE_DIR": str(tmp_path / "codex-state"),
        }
    )
    return env


def _watch_command(session_id: str, timeout: float) -> list[str]:
    return [
        sys.executable,
        "-c",
        "from mansio_client.agent.cli import main; main()",
        "watch",
        "--format",
        "plain",
        "--channels",
        COORDINATION,
        "--session-id",
        session_id,
        "--timeout",
        str(timeout),
        "--interval",
        "0.1",
    ]


def test_wake_idle_resume_watcher(live_server: LiveServer, tmp_path: Path) -> None:
    """An idle watcher exits 0; a later message wakes once and advances the cursor."""
    server = live_server
    tokens = _register_agents(server, A_ID, B_ID)
    _prepare_project(server, tokens)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    env = _watch_env(server, B_ID, tokens[B_ID], tmp_path)

    idle = subprocess.run(
        _watch_command(WATCH_SESSION, 0.8),
        cwd=workspace,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert idle.returncode == 0, idle.stderr
    assert idle.stderr == ""

    watcher = subprocess.Popen(
        _watch_command(WATCH_SESSION, 8.0),
        cwd=workspace,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        sender = _client(server, A_ID, tokens[A_ID])
        try:
            time.sleep(0.4)
            sent_id = sender.channel_send(COORDINATION, "wake-payload")
        finally:
            sender.close()
        stdout, stderr = watcher.communicate(timeout=10)
    finally:
        if watcher.poll() is None:
            watcher.kill()
            watcher.wait(timeout=5)

    assert watcher.returncode == 2, (stdout, stderr)
    assert stdout == ""
    assert "Wakeup: 1 new message(s) were consumed." in stderr
    assert f"#{COORDINATION}" in stderr
    assert f"id={sent_id}" in stderr
    assert f"{A_ID}: wake-payload" in stderr

    resumed = subprocess.run(
        _watch_command(WATCH_SESSION, 0.6),
        cwd=workspace,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert resumed.returncode == 0, resumed.stderr
    assert resumed.stderr == ""

    inspector = _client(server, B_ID, tokens[B_ID], session_id=WATCH_SESSION)
    try:
        messages = inspector.channel_read(COORDINATION)
        assert [message.payload for message in messages] == ["wake-payload"]
    finally:
        inspector.close()


def test_lease_retry_and_restart_resume(live_server: LiveServer) -> None:
    """An expired lease retries, and SQLite keeps state across a server restart."""
    server = live_server
    tokens = _register_agents(server, A_ID, B_ID)
    _prepare_project(server, tokens)

    a = _client(server, A_ID, tokens[A_ID])
    b = _client(server, B_ID, tokens[B_ID], session_id=RESTART_SESSION)
    try:
        a.channel_send(COORDINATION, "before-restart")
        assert [message.payload for message in b.channel_poll(COORDINATION)] == ["before-restart"]
        task_id = a.queue_publish(TASKS, "retry-after-crash")
        claimed = b.queue_claim(TASKS, lease_seconds=1)
        assert claimed is not None and claimed.id == task_id
        claimed_at = time.monotonic()
    finally:
        b.close()
        a.close()

    server.restart()

    a = _client(server, A_ID, tokens[A_ID])
    b = _client(server, B_ID, tokens[B_ID], session_id=RESTART_SESSION)
    try:
        assert a.registry_lookup(B_ID) is True
        assert b.channel_poll(COORDINATION) == []
        assert [message.payload for message in b.channel_read(COORDINATION)] == ["before-restart"]

        remaining = 1.3 - (time.monotonic() - claimed_at)
        if remaining > 0:
            time.sleep(remaining)
        reclaimed = a.queue_claim(TASKS, lease_seconds=30)
        assert reclaimed is not None and reclaimed.id == task_id
        acked = a.queue_ack(task_id)
        assert acked is not None and acked.status == "completed"

        a.channel_send(COORDINATION, "after-restart")
        assert [message.payload for message in b.channel_poll(COORDINATION)] == ["after-restart"]
    finally:
        a.close()
        b.close()
