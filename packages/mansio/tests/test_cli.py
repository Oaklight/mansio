"""Tests for mansio CLI."""

import argparse
import json
import os
import select
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from conftest import create_project_namespace
from mansio import MansioServer
from mansio.adapters import HttpAdapter
from mansio.adapters.http import _NO_TOKENS_MESSAGE
from mansio.backends import MemoryBackend
from mansio.bus import Bus
from mansio.cli import (
    _MAILDIR_TOKEN_DB_NAME,
    _check_network_exposure,
    _create_token_store,
    _parse_host_port,
    _parse_irc_users,
    _redact_token,
    _resolve_admin_auth,
    _resolve_token_db_path,
    parse_args,
)
from mansio.token_store import TokenStore
from mansio_client import MansioClient

# ── Parse Args ────────────────────────────────────────────────────


class TestParseArgsServe:
    """Tests for serve subcommand argument parsing."""

    def test_defaults_no_subcommand(self):
        """No subcommand defaults to serve."""
        args = parse_args([])
        assert args.command == "serve"
        assert args.db is None  # default handled in _create_bus
        assert args.admin_port == 8741
        assert args.http is None
        assert args.remote is False
        assert args.token is None
        assert args.admin_password is None
        assert args.host is None
        assert args.no_ui is False
        assert args.log_level == "INFO"
        assert args.nats is None

    def test_explicit_serve(self):
        args = parse_args(["serve"])
        assert args.command == "serve"

    def test_serve_custom_db(self):
        args = parse_args(["serve", "-d", "custom.db"])
        assert args.db == "custom.db"

    def test_serve_http_port_only(self):
        args = parse_args(["serve", "--http", "8742"])
        assert args.http == "8742"

    def test_serve_http_host_port(self):
        args = parse_args(["serve", "--http", "0.0.0.0:8742"])
        assert args.http == "0.0.0.0:8742"

    def test_serve_admin_port(self):
        args = parse_args(["serve", "--admin-port", "9000"])
        assert args.admin_port == 9000

    def test_serve_remote(self):
        args = parse_args(["serve", "--remote"])
        assert args.remote is True

    def test_serve_token(self):
        args = parse_args(["serve", "--token", "my-secret"])
        assert args.token == "my-secret"

    def test_serve_no_ui(self):
        args = parse_args(["serve", "--no-ui"])
        assert args.no_ui is True

    def test_serve_log_level(self):
        args = parse_args(["serve", "--log-level", "DEBUG"])
        assert args.log_level == "DEBUG"

    def test_serve_invalid_log_level(self):
        with pytest.raises(SystemExit):
            parse_args(["serve", "--log-level", "TRACE"])

    def test_serve_irc(self):
        args = parse_args(["serve", "--irc", "irc.example.com:6667"])
        assert args.irc == "irc.example.com:6667"

    def test_serve_irc_nick(self):
        args = parse_args(["serve", "--irc", "host:6667", "--irc-nick", "mybot"])
        assert args.irc_nick == "mybot"

    def test_serve_irc_channels(self):
        args = parse_args(["serve", "--irc", "host:6667", "--irc-channels", "tasks", "sync"])
        assert args.irc_channels == ["tasks", "sync"]

    def test_serve_irc_ssl(self):
        args = parse_args(["serve", "--irc", "host:6697", "--irc-ssl"])
        assert args.irc_ssl is True

    def test_serve_irc_user_is_repeatable(self):
        args = parse_args(
            [
                "serve",
                "--irc",
                "host:6667",
                "--irc-user",
                "alice=alice-agent-1",
                "--irc-user",
                "bob=bob-agent-2",
            ]
        )
        assert args.irc_user == ["alice=alice-agent-1", "bob=bob-agent-2"]

    def test_serve_nats(self):
        args = parse_args(["serve", "--nats", "nats://localhost:4222"])
        assert args.nats == "nats://localhost:4222"
        assert args.db is None
        assert args.maildir is None

    def test_serve_nats_mutually_exclusive_with_db(self):
        with pytest.raises(SystemExit):
            parse_args(["serve", "--nats", "nats://localhost:4222", "-d", "test.db"])

    def test_serve_nats_mutually_exclusive_with_maildir(self):
        with pytest.raises(SystemExit):
            parse_args(["serve", "--nats", "nats://localhost:4222", "--maildir", "/tmp/mail"])

    def test_serve_host(self):
        args = parse_args(["serve", "--host", "192.168.1.100"])
        assert args.host == "192.168.1.100"

    def test_serve_admin_password(self):
        args = parse_args(["serve", "--admin-password", "my-secret"])
        assert args.admin_password == "my-secret"

    def test_serve_admin_password_and_token_both_set(self):
        """Both --admin-password and --token can be parsed (conflict checked at runtime)."""
        args = parse_args(["serve", "--admin-password", "pw1", "--token", "pw2"])
        assert args.admin_password == "pw1"
        assert args.token == "pw2"

    def test_serve_irc_defaults(self):
        args = parse_args(["serve"])
        assert args.irc is None
        assert args.irc_nick == "mansio-bot"
        assert args.irc_channels is None
        assert args.irc_user is None
        assert args.irc_ssl is False


# ── Helpers ───────────────────────────────────────────────────────


class TestParseHostPort:
    """Tests for _parse_host_port."""

    def test_port_only(self):
        assert _parse_host_port("8742") == ("127.0.0.1", 8742)

    def test_host_and_port(self):
        assert _parse_host_port("0.0.0.0:8742") == ("0.0.0.0", 8742)

    def test_custom_default_host(self):
        assert _parse_host_port("9000", default_host="0.0.0.0") == ("0.0.0.0", 9000)

    def test_invalid_port(self):
        with pytest.raises(argparse.ArgumentTypeError):
            _parse_host_port("abc")

    def test_invalid_host_port(self):
        with pytest.raises(argparse.ArgumentTypeError):
            _parse_host_port("host:abc")


class TestParseIrcUsers:
    """Tests for --irc-user parsing."""

    def test_empty_values(self):
        assert _parse_irc_users(None, MagicMock()) == {}

    def test_repeated_pairs(self):
        logger = MagicMock()
        users = _parse_irc_users(["alice=alice-agent-1", "bob=bob-agent-2"], logger)
        assert users == {"alice": "alice-agent-1", "bob": "bob-agent-2"}
        logger.error.assert_not_called()

    @pytest.mark.parametrize("value", ["alice", "=alice-agent-1", "alice=", ""])
    def test_malformed_value_exits(self, value):
        logger = MagicMock()
        with pytest.raises(SystemExit) as exc:
            _parse_irc_users([value], logger)
        assert exc.value.code == 1
        logger.error.assert_called_once()

    def test_repeated_nick_exits(self):
        """An exact duplicate nick must not be overwritten silently."""
        logger = MagicMock()
        with pytest.raises(SystemExit) as exc:
            _parse_irc_users(["alice=alice-agent-1", "alice=alice-agent-2"], logger)
        assert exc.value.code == 1
        logger.error.assert_called_once()
        assert logger.error.call_args.kwargs["nick"] == "alice"
        assert logger.error.call_args.kwargs["previous"] == "alice-agent-1"
        assert logger.error.call_args.kwargs["value"] == "alice-agent-2"

    def test_user_id_validation_is_deferred_to_the_adapter(self):
        """A syntactically valid NICK=USER pair passes the CLI layer."""
        logger = MagicMock()
        users = _parse_irc_users(["alice=Bad ID"], logger)
        assert users == {"alice": "Bad ID"}
        logger.error.assert_not_called()


class TestRedactToken:
    """Tests for token redaction."""

    def test_long_token(self):
        token = "sk-abcdef1234567890abcdef1234567890abcdef1234567890"
        result = _redact_token(token)
        assert result.startswith("sk-abcde")
        assert result.endswith("7890")
        assert "..." in result
        assert len(result) < len(token)

    def test_short_token(self):
        assert _redact_token("short") == "short"

    def test_exact_boundary(self):
        token = "a" * 12  # head=8 + tail=4 = 12
        assert _redact_token(token) == token

    def test_one_over_boundary(self):
        token = "a" * 13
        result = _redact_token(token)
        assert result == "aaaaaaaa...aaaa"

    def test_custom_head_tail(self):
        result = _redact_token("abcdefghij", head=3, tail=2)
        assert result == "abc...ij"


# ── CLI Subprocess Tests ──────────────────────────────────────────


class TestCliSubprocess:
    """Test CLI via subprocess."""

    def test_version_flag(self):
        result = subprocess.run(
            [sys.executable, "-m", "mansio.cli", "--version"],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0
        assert "mansio" in result.stdout

    def test_help_flag(self):
        result = subprocess.run(
            [sys.executable, "-m", "mansio.cli", "--help"],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0
        assert "serve" in result.stdout

    def test_serve_help(self):
        result = subprocess.run(
            [sys.executable, "-m", "mansio.cli", "serve", "--help"],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0
        assert "--http" in result.stdout
        assert "--admin-port" in result.stdout
        assert "--nats" in result.stdout
        assert "--host" in result.stdout
        assert "--admin-password" in result.stdout


# ── Integration Tests ─────────────────────────────────────────────


@pytest.fixture()
def http_server_url():
    """Start a MansioServer with HttpAdapter on a random port, yield URL."""
    bus = Bus(backend=MemoryBackend())
    create_project_namespace(bus, "follow", owner="follow-seed")
    bus.create_channel(
        "project:follow/follow-ch",
        "follow-seed",
        visibility="public",
        namespace="project:follow",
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


class TestMansioClientCliFollow:
    """Exercises the mansio-client CLI's poll --follow over a real SSE server.

    Lives in the server suite because the client-only CI job cannot start a
    server. The subprocess runs ``python -m mansio_client.cli`` with this
    repository on PYTHONPATH rather than an installed console script.
    """

    def test_follow_streams_new_messages_only(self, http_server_url: str) -> None:
        repo = Path(__file__).resolve().parents[3]
        env = dict(os.environ)
        paths = [
            str(repo / "packages" / "mansio-client" / "src"),
            str(repo / "packages" / "mansio-core" / "src"),
            str(repo / "packages" / "mansio" / "src"),
        ]
        if env.get("PYTHONPATH"):
            paths.append(env["PYTHONPATH"])
        env["PYTHONPATH"] = os.pathsep.join(paths)

        channel = "project:follow/follow-ch"
        seed = MansioClient(http_server_url, "follow-seed")
        seed.channel_send(channel, "before")
        seed.close()

        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "mansio_client.cli",
                "-s",
                http_server_url,
                "--user-id",
                "follower",
                "poll",
                "-c",
                channel,
                "--follow",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        try:
            sender = MansioClient(http_server_url, "follow-sender")
            ready = False
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline and not ready:
                sender.channel_send(channel, "live")
                ready, _, _ = select.select([proc.stdout], [], [], 0.5)
            sender.close()

            assert ready, "poll --follow produced no output within 15s"
            msg = json.loads(proc.stdout.readline())
            assert msg["payload"] == "live"
            assert msg["sender"] == "follow-sender"

            proc.send_signal(signal.SIGINT)
            assert proc.wait(timeout=5) == 0
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


# ── Serve Startup and Network Exposure Guard ──────────────────────


class _RecordingLogger:
    """Structlog-shaped logger that records calls instead of emitting them.

    Only accepts ``(event, **kwargs)``, matching the vendored ``BoundLogger``
    signature, so a printf-style call raises here exactly as it does at runtime.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict]] = []

    def _record(self, level: str, event: str, **kwargs) -> None:
        self.calls.append((level, event, kwargs))

    def debug(self, event: str, **kwargs) -> None:
        self._record("debug", event, **kwargs)

    def info(self, event: str, **kwargs) -> None:
        self._record("info", event, **kwargs)

    def warning(self, event: str, **kwargs) -> None:
        self._record("warning", event, **kwargs)

    def error(self, event: str, **kwargs) -> None:
        self._record("error", event, **kwargs)


def _free_port() -> int:
    """Reserve and release a port, returning its number."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class TestCreateTokenStore:
    """A token store can be built for every message backend unless --no-auth is set."""

    def test_maildir_backend_builds_store_with_default_path(self, tmp_path):
        """The maildir directory need not exist yet — _create_token_store
        makes it, independent of whether the bus has already been built."""
        maildir = tmp_path / "md"
        args = parse_args(["serve", "--maildir", str(maildir)])
        logger = _RecordingLogger()

        store = _create_token_store(args, logger)

        assert store is not None
        level, event, kwargs = logger.calls[-1]
        assert level == "info"
        assert "%s" not in event
        assert kwargs["token_db"] == str(maildir / _MAILDIR_TOKEN_DB_NAME)

    def test_nats_backend_builds_store_with_explicit_token_db(self, tmp_path):
        token_db = str(tmp_path / "tokens.db")
        args = parse_args(["serve", "--nats", "nats://localhost:4222", "--token-db", token_db])
        logger = _RecordingLogger()

        store = _create_token_store(args, logger)

        assert store is not None
        level, _event, kwargs = logger.calls[-1]
        assert level == "info"
        assert kwargs["token_db"] == token_db

    def test_nats_backend_without_token_db_refuses(self):
        args = parse_args(["serve", "--nats", "nats://localhost:4222"])
        logger = _RecordingLogger()

        with pytest.raises(SystemExit) as exc:
            _create_token_store(args, logger)

        assert exc.value.code == 1
        level, event, _kwargs = logger.calls[-1]
        assert level == "error"
        assert "%s" not in event

    def test_no_auth_returns_none(self, tmp_path):
        args = parse_args(["serve", "--db", str(tmp_path / "m.db"), "--no-auth"])
        assert _create_token_store(args, _RecordingLogger()) is None

    def test_no_auth_skips_the_nats_token_db_requirement(self):
        """--no-auth returns before --token-db would even be checked."""
        args = parse_args(["serve", "--nats", "nats://localhost:4222", "--no-auth"])
        assert _create_token_store(args, _RecordingLogger()) is None

    def test_sqlite_backend_builds_store(self, tmp_path):
        args = parse_args(["serve", "--db", str(tmp_path / "m.db")])
        assert _create_token_store(args, _RecordingLogger()) is not None

    def test_max_account_keys_flag_is_applied_and_validated(self, tmp_path):
        args = parse_args(["serve", "--db", str(tmp_path / "m.db"), "--max-account-keys", "5"])
        store = _create_token_store(args, _RecordingLogger())
        assert store is not None and store.max_account_keys == 5
        with pytest.raises(SystemExit):
            parse_args(["serve", "--db", str(tmp_path / "m.db"), "--max-account-keys", "0"])


class TestResolveTokenDbPath:
    """The token store's file is independent of the message backend.

    Every default is a path that belongs to the deployment (the message
    database, or the operator-named --maildir directory) rather than to the
    shell's cwd, so starting the same server from a different directory
    can't silently open a different, empty token store.
    """

    def test_sqlite_backend_defaults_to_message_db(self, tmp_path):
        db_path = str(tmp_path / "m.db")
        args = parse_args(["serve", "--db", db_path])
        assert _resolve_token_db_path(args) == db_path

    def test_maildir_backend_defaults_inside_its_own_directory(self, tmp_path):
        maildir = str(tmp_path / "md")
        args = parse_args(["serve", "--maildir", maildir])
        assert _resolve_token_db_path(args) == str(tmp_path / "md" / _MAILDIR_TOKEN_DB_NAME)

    def test_nats_backend_has_no_default(self):
        args = parse_args(["serve", "--nats", "nats://localhost:4222"])
        assert _resolve_token_db_path(args) is None

    def test_explicit_token_db_wins_for_sqlite_backend(self, tmp_path):
        token_db = str(tmp_path / "tokens.db")
        args = parse_args(["serve", "--db", str(tmp_path / "m.db"), "--token-db", token_db])
        assert _resolve_token_db_path(args) == token_db

    def test_explicit_token_db_wins_for_maildir_backend(self, tmp_path):
        token_db = str(tmp_path / "tokens.db")
        args = parse_args(["serve", "--maildir", str(tmp_path / "md"), "--token-db", token_db])
        assert _resolve_token_db_path(args) == token_db

    def test_explicit_token_db_satisfies_nats_backend(self, tmp_path):
        token_db = str(tmp_path / "tokens.db")
        args = parse_args(["serve", "--nats", "nats://localhost:4222", "--token-db", token_db])
        assert _resolve_token_db_path(args) == token_db


class TestResolveAdminAuth:
    """Admin auth resolution must not crash when auto-generating a password."""

    def test_remote_without_password_autogenerates(self):
        args = parse_args(["serve", "--remote"])
        logger = _RecordingLogger()

        admin_host, admin_password = _resolve_admin_auth(args, logger)

        assert admin_host == "0.0.0.0"
        assert admin_password
        level, event, kwargs = logger.calls[-1]
        assert level == "warning"
        assert "%s" not in event
        assert kwargs["admin_host"] == "0.0.0.0"

    def test_explicit_password_is_kept(self):
        args = parse_args(["serve", "--remote", "--admin-password", "hunter2"])
        admin_host, admin_password = _resolve_admin_auth(args, _RecordingLogger())
        assert (admin_host, admin_password) == ("0.0.0.0", "hunter2")

    def test_localhost_default_has_no_password(self):
        admin_host, admin_password = _resolve_admin_auth(parse_args(["serve"]), _RecordingLogger())
        assert (admin_host, admin_password) == ("127.0.0.1", None)


class TestCheckNetworkExposure:
    """The startup guard weighs the API bind host, not just the admin host."""

    @staticmethod
    def _check(argv: list[str]) -> _RecordingLogger:
        logger = _RecordingLogger()
        _check_network_exposure(parse_args(["serve", *argv]), logger)
        return logger

    def _expect_refusal(self, argv: list[str]) -> dict:
        logger = _RecordingLogger()
        with pytest.raises(SystemExit) as exc:
            _check_network_exposure(parse_args(["serve", *argv]), logger)
        assert exc.value.code == 1
        level, _event, kwargs = logger.calls[-1]
        assert level == "error"
        return kwargs

    def test_no_auth_with_off_host_api_refuses(self):
        kwargs = self._expect_refusal(["--http", "0.0.0.0:8742", "--no-auth"])
        assert kwargs["api_host"] == "0.0.0.0"

    def test_no_auth_with_routable_api_host_refuses(self):
        self._expect_refusal(["--http", "100.115.203.108:8782", "--no-auth"])

    def test_no_auth_with_remote_admin_refuses(self):
        self._expect_refusal(["--remote", "--no-auth"])

    def test_no_auth_on_localhost_is_allowed(self):
        assert self._check(["--http", "127.0.0.1:8742", "--no-auth"]).calls == []

    def test_no_auth_with_bare_port_is_allowed(self):
        """A bare --http port defaults to loopback, so it is not exposed."""
        assert self._check(["--http", "8742", "--no-auth"]).calls == []

    @pytest.mark.parametrize(
        "backend", [["--maildir", "/tmp/mansio-guard-md"], ["--nats", "nats://localhost:4222"]]
    )
    def test_maildir_or_nats_off_host_api_is_allowed(self, backend):
        """Every backend gets its own token store now, so this is no different
        from the SQLite backend — auth is enforced, not skipped."""
        argv = [*backend, "--http", "0.0.0.0:8742"]
        assert self._check(argv).calls == []

    def test_maildir_backend_on_localhost_is_allowed(self, tmp_path):
        argv = ["--maildir", str(tmp_path / "md"), "--http", "127.0.0.1:8742"]
        assert self._check(argv).calls == []

    def test_maildir_backend_with_remote_admin_only_is_allowed(self, tmp_path):
        """No --http means no API is bound at all."""
        assert self._check(["--maildir", str(tmp_path / "md"), "--remote"]).calls == []

    def test_sqlite_backend_off_host_api_is_allowed(self, tmp_path):
        argv = ["--db", str(tmp_path / "m.db"), "--http", "0.0.0.0:8742"]
        assert self._check(argv).calls == []

    def test_override_flag_warns_instead_of_refusing(self):
        argv = [
            "--http",
            "0.0.0.0:8742",
            "--no-auth",
            "--insecure-allow-unauthenticated-network-api",
        ]
        level, _event, kwargs = self._check(argv).calls[-1]
        assert level == "warning"
        assert kwargs["api_host"] == "0.0.0.0"

    def test_override_flag_defaults_off(self):
        assert parse_args(["serve"]).insecure_allow_unauthenticated_network_api is False


class TestServeStartsUp:
    """End-to-end: ``mansio serve`` reaches a serving state and stays there.

    ``/health`` is in ``_PUBLIC_PATHS`` and bypasses the auth middleware
    entirely, so a passing health check alone does not prove the server is
    reachable for real traffic — it stayed green even when a missing
    ``allow_unauthenticated`` wiring made every ``/v1/*`` endpoint return 403.
    Each test below also probes a real ``/v1/*`` endpoint and asserts the
    response that matches its own backend/auth configuration.
    """

    @staticmethod
    def _get(url: str, headers: dict[str, str] | None = None) -> tuple[int, dict]:
        """GET ``url`` and return (status_code, parsed_json_body) either way."""
        request = urllib.request.Request(url, headers=headers or {})
        try:
            with urllib.request.urlopen(request, timeout=5) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    @classmethod
    def _serve_until_healthy(cls, argv: list[str], port: int, probe) -> None:
        """Start ``mansio serve``, wait for /health, then run ``probe(port)``.

        ``probe`` runs while the server is still up, before it is torn down,
        so it can assert on a real ``/v1/*`` endpoint rather than just the
        auth-exempt health check.
        """
        proc = subprocess.Popen(
            [sys.executable, "-m", "mansio.cli", "serve", *argv],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        try:
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    output = proc.stdout.read() if proc.stdout else ""
                    pytest.fail(f"serve exited with {proc.returncode}:\n{output}")
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1) as r:
                        assert r.status == 200
                        break
                except (urllib.error.URLError, OSError):
                    time.sleep(0.2)
            else:
                pytest.fail("serve never became healthy")
            probe(port)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=10)

    def test_maildir_backend_serves(self, tmp_path):
        """A maildir server gets a token store like every other backend.

        A token is created in the --token-db file before startup, so the
        probe proves auth is wired end to end: an unauthenticated request
        is rejected, and the token created in that file is accepted.
        """
        token_db = tmp_path / "tokens.db"
        token = TokenStore(str(token_db)).create_token(user_id="agent-a")["token"]

        def probe(port: int) -> None:
            url = f"http://127.0.0.1:{port}/v1/channels"
            status, body = self._get(url)
            assert status == 401, body
            status, body = self._get(url, headers={"Authorization": f"Bearer {token}"})
            assert status == 200, body
            assert "channels" in body

        port = _free_port()
        self._serve_until_healthy(
            [
                "--maildir",
                str(tmp_path / "md"),
                # Keep the token store inside tmp_path — with no --token-db,
                # a maildir server defaults to a file relative to its cwd.
                "--token-db",
                str(token_db),
                "--http",
                f"127.0.0.1:{port}",
                "--admin-port",
                str(_free_port()),
            ],
            port,
            probe,
        )

    def test_remote_without_admin_password_serves(self, tmp_path):
        """The Docker image's default command shape: --remote, no --admin-password.

        This backend (sqlite) does get a token store, so auth is enforced.
        No tokens have been created yet, so /v1/channels must still 403 — but
        specifically with the "no tokens configured" message, proving the
        token store is wired up rather than silently missing (which would
        produce the "no token store" message instead).
        """

        def probe(port: int) -> None:
            status, body = self._get(f"http://127.0.0.1:{port}/v1/channels")
            assert status == 403, body
            assert body.get("message") == _NO_TOKENS_MESSAGE, body

        port = _free_port()
        self._serve_until_healthy(
            [
                "--db",
                str(tmp_path / "m.db"),
                "--http",
                f"127.0.0.1:{port}",
                "--remote",
                "--admin-port",
                str(_free_port()),
            ],
            port,
            probe,
        )
