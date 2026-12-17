"""Tests for ``mansio-agent doctor`` against a loopback stub server."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from mansio_client.agent import cli, doctor

TOKEN = "secret-token-value"

_ENV_NAMES = (
    "MANSIO_URL",
    "MANSIO_USER_ID",
    "MANSIO_TOKEN",
    "MANSIO_CHANNELS",
    "MANSIO_AGENT_ID",
    "PIAZZA_URL",
    "PIAZZA_AGENT_ID",
    "PIAZZA_TOKEN",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in _ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(tmp_path)


class _Handler(BaseHTTPRequestHandler):
    server: _StubServer

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def _json(self, data: dict, status: int = 200) -> None:
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self) -> bool:
        if self.server.expected_token is None:
            return True
        return self.headers.get("Authorization") == f"Bearer {self.server.expected_token}"

    def do_GET(self) -> None:
        if self.path == "/v1/auth/check":
            return self._json({"auth_mode": self.server.auth_mode, "has_tokens": False})
        if self.path == "/v1/channels":
            if not self._authorized():
                return self._json({"error": "Unauthorized"}, 401)
            return self._json({"channels": ["project:example/general", "project:example/inbox"]})
        if self.path.startswith("/v1/presence/"):
            if not self._authorized():
                return self._json({"error": "Unauthorized"}, 401)
            user = self.path.split("?")[0].rsplit("/", 1)[1]
            row = self.server.rows.get(user)
            if row is None:
                return self._json({"error": "not found"}, 404)
            return self._json(
                {"user_id": user, "status": "online", "last_seen": "2026-01-01T00:00:00Z", **row}
            )
        if self.path.startswith("/v1/presence"):
            if not self._authorized():
                return self._json({"error": "Unauthorized"}, 401)
            return self._json(
                {
                    "agents": [
                        {
                            "user_id": "agent-1",
                            "status": "online",
                            "last_seen": "2026-01-01T00:00:00Z",
                            "metadata": None,
                        }
                    ]
                }
            )
        return self._json({"error": "not found"}, 404)

    def do_POST(self) -> None:
        if self.path != "/v1/presence/heartbeat":
            return self._json({"error": "not found"}, 404)
        if not self._authorized():
            return self._json({"error": "Unauthorized"}, 401)
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length) or b"{}")
        requested = body.get("user_id")
        if self.server.disabled:
            return self._json({"error": "account_disabled", "message": "disabled"}, 403)
        if self.server.bound_user not in (None, requested):
            return self._json(
                {
                    "error": "Forbidden",
                    "message": (
                        f"Token bound to '{self.server.bound_user}', "
                        f"cannot heartbeat as '{requested}'"
                    ),
                },
                403,
            )
        # Like the server: an absent metadata replaces the row's metadata.
        self.server.rows[requested] = {"metadata": body.get("metadata")}
        return self._json({})


class _StubServer(ThreadingHTTPServer):
    auth_mode = "disabled"
    expected_token: str | None = None
    bound_user: str | None = None
    disabled = False

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.rows: dict[str, dict] = {}


@pytest.fixture()
def server() -> Iterator[_StubServer]:
    instance = _StubServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=instance.serve_forever, daemon=True)
    thread.start()
    try:
        yield instance
    finally:
        instance.shutdown()
        instance.server_close()
        thread.join(timeout=5)


@pytest.fixture(autouse=True)
def _fake_binaries(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(doctor.sys, "argv", ["/usr/bin/mansio-agent"])


def _url(server: _StubServer) -> str:
    host, port = server.server_address[:2]
    return f"http://{host}:{port}"


def test_doctor_ok(server: _StubServer) -> None:
    server.auth_mode = "required"
    server.expected_token = TOKEN
    lines: list[str] = []

    code = doctor.run(url=_url(server), user_id="agent-1", token=TOKEN, out=lines.append)

    assert code == 0
    text = "\n".join(lines)
    assert "[ok] mansio-mcp" in text
    assert "[ok] mansio-agent" in text
    assert "[ok] reachable" in text
    assert "[ok] auth: required" in text
    assert "[ok] channels: 2 visible" in text
    assert "[ok] heartbeat" in text
    assert "[ok] agent roster (mansio_agents): 1 agents" in text
    assert TOKEN not in text


def test_doctor_binding_pass_and_fail(server: _StubServer) -> None:
    server.auth_mode = "required"
    server.expected_token = TOKEN
    server.bound_user = "agent-1"
    lines: list[str] = []
    assert doctor.run(url=_url(server), user_id="agent-1", token=TOKEN, out=lines.append) == 0
    assert "[ok] token/id binding" in "\n".join(lines)

    lines.clear()
    code = doctor.run(url=_url(server), user_id="claude-code-web-1", token=TOKEN, out=lines.append)
    text = "\n".join(lines)
    assert code == 1
    assert "[FAIL] token/id binding" in text
    assert "Token bound to 'agent-1'" in text
    assert "--id" in text
    assert TOKEN not in text


def test_doctor_403_not_binding_has_no_reinstall_hint(server: _StubServer) -> None:
    server.disabled = True
    lines: list[str] = []
    code = doctor.run(url=_url(server), user_id="agent-1", token=None, out=lines.append)
    text = "\n".join(lines)
    assert code == 1
    assert "[FAIL] heartbeat" in text
    assert "token/id binding" not in text
    assert "--id" not in text


def test_doctor_keeps_presence_metadata(server: _StubServer) -> None:
    server.rows["agent-1"] = {"metadata": {"role": "reviewer"}}
    code = doctor.run(url=_url(server), user_id="agent-1", token=None, out=lambda _: None)
    assert code == 0
    assert server.rows["agent-1"]["metadata"] == {"role": "reviewer"}


def test_doctor_disabled_auth(server: _StubServer) -> None:
    lines: list[str] = []
    code = doctor.run(url=_url(server), user_id="agent-1", token=None, out=lines.append)
    assert code == 0
    assert "[ok] auth: disabled" in "\n".join(lines)


def test_doctor_reports_channel_auth_failure(server: _StubServer) -> None:
    server.auth_mode = "required"
    server.expected_token = "right-token"
    lines: list[str] = []

    code = doctor.run(url=_url(server), user_id="agent-1", token="wrong-token", out=lines.append)

    assert code == 1
    text = "\n".join(lines)
    assert "[FAIL] channels" in text
    assert "401" in text


def test_doctor_missing_token(server: _StubServer) -> None:
    server.auth_mode = "required"
    server.expected_token = TOKEN
    lines: list[str] = []

    code = doctor.run(url=_url(server), user_id="agent-1", token=None, out=lines.append)

    assert code == 1
    text = "\n".join(lines)
    assert "[FAIL] token" in text
    assert "export MANSIO_TOKEN" in text


def test_doctor_unreachable() -> None:
    lines: list[str] = []
    code = doctor.run(url="http://127.0.0.1:1", user_id="agent-1", token=None, out=lines.append)
    assert code == 1
    assert "[FAIL] reachable" in "\n".join(lines)


def test_doctor_missing_binaries(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor.shutil, "which", lambda name: None)
    lines: list[str] = []
    code = doctor.run(url=None, user_id=None, token=None, out=lines.append)
    assert code == 1
    text = "\n".join(lines)
    assert "[FAIL] mansio-mcp" in text
    assert "[FAIL] mansio-agent" in text


def test_doctor_missing_url() -> None:
    lines: list[str] = []
    code = doctor.run(url=None, user_id="agent-1", token=None, out=lines.append)
    assert code == 1
    assert "[FAIL] url" in "\n".join(lines)


def test_doctor_notes_codex_hook_review(tmp_path: Path, server: _StubServer) -> None:
    hooks = tmp_path / ".codex" / "hooks.json"
    hooks.parent.mkdir()
    hooks.write_text(
        json.dumps(
            {
                "hooks": {
                    "SessionStart": [
                        {
                            "matcher": "startup|resume",
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": "mansio-agent poll --format codex",
                                    "timeout": 15,
                                }
                            ],
                        }
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    lines: list[str] = []
    code = doctor.run(
        url=_url(server), user_id="agent-1", token=None, out=lines.append, cwd=tmp_path
    )
    assert code == 0
    assert "[note] Codex: review the installed hook with /hooks" in "\n".join(lines)


def test_doctor_reads_connection_from_the_installed_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    server: _StubServer,
    capsys: pytest.CaptureFixture[str],
) -> None:
    server.auth_mode = "disabled"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    cli.main(["install", "claude-code", "--url", _url(server), "--id", "claude-code-demo-1"])
    capsys.readouterr()

    cli.main(["doctor"])

    out = capsys.readouterr().out
    assert f"[ok] url: {_url(server)}" in out
    assert "[ok] user-id: claude-code-demo-1" in out
    assert "[ok] reachable" in out
    assert "[ok] heartbeat" in out


def test_cli_doctor_json_is_one_object(
    server: _StubServer, capsys: pytest.CaptureFixture[str]
) -> None:
    cli.main(["doctor", "--url", _url(server), "--id", "agent-1", "--token", TOKEN, "--json"])

    out = capsys.readouterr().out.strip()
    assert "\n" not in out
    payload = json.loads(out)
    assert payload["ok"] is True
    assert any(c["name"] == "heartbeat" and c["ok"] for c in payload["checks"])
    assert TOKEN not in out


def test_doctor_fails_when_nothing_supplies_the_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)

    with pytest.raises(SystemExit) as exc:
        cli.main(["doctor"])

    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert "[FAIL] url" in out
    assert "export MANSIO_URL" in out
    assert "[FAIL] user-id" in out
    assert "export MANSIO_USER_ID" in out


def test_doctor_reports_codex_idle_wake_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, server: _StubServer
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    lines: list[str] = []

    code = doctor.run(
        url=_url(server),
        user_id="agent-1",
        token=None,
        runtime="codex",
        out=lines.append,
        cwd=tmp_path,
    )

    assert code == 1
    text = "\n".join(lines)
    assert "[ok] wake codex: verified" in text
    assert "codex queue" in text
    assert "0.162.1" in text
    assert "[FAIL] wake codex hook: managed Stop hook is not installed" in text


def test_doctor_reports_verified_opencode_and_missing_plugin(
    tmp_path: Path, server: _StubServer
) -> None:
    lines: list[str] = []

    code = doctor.run(
        url=_url(server),
        user_id="agent-1",
        token=None,
        runtime="opencode",
        out=lines.append,
        cwd=tmp_path,
    )

    assert code == 1
    text = "\n".join(lines)
    assert "[ok] wake opencode: verified" in text
    assert "session.idle" in text
    assert "[FAIL] wake opencode plugin: managed wake plugin is not configured" in text


def test_cli_doctor_accepts_the_opencode_target(
    tmp_path: Path, server: _StubServer, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["doctor", "opencode", "--url", _url(server), "--id", "agent-1"])

    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert "unknown doctor target" not in out
    assert "[ok] wake opencode: verified" in out
    assert "[FAIL] wake opencode plugin" in out
    assert not (tmp_path / ".opencode").exists()


def test_doctor_reports_installed_opencode_wake_plugin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, server: _StubServer
) -> None:
    cli.main(["install", "opencode", "--url", _url(server), "--id", "agent-1"])
    lines: list[str] = []

    code = doctor.run(
        url=_url(server),
        user_id="agent-1",
        token=None,
        runtime="opencode",
        out=lines.append,
        cwd=tmp_path,
    )

    assert code == 0
    text = "\n".join(lines)
    assert "[ok] wake opencode: verified" in text
    assert "[ok] wake opencode plugin: managed wake plugin configured" in text


def test_doctor_reports_verified_agy_and_missing_hook(tmp_path: Path, server: _StubServer) -> None:
    lines: list[str] = []

    code = doctor.run(
        url=_url(server),
        user_id="agent-1",
        token=None,
        runtime="agy",
        out=lines.append,
        cwd=tmp_path,
    )

    assert code == 1
    text = "\n".join(lines)
    assert "[ok] wake agy: verified" in text
    assert "executionNum == 0" in text
    assert "[FAIL] wake agy hook: managed Stop hook is not installed" in text


def test_doctor_reports_installed_agy_wake_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, server: _StubServer
) -> None:
    cli.main(["install", "agy", "--url", _url(server), "--id", "agent-1"])
    lines: list[str] = []

    code = doctor.run(
        url=_url(server),
        user_id="agent-1",
        token=None,
        runtime="agy",
        out=lines.append,
        cwd=tmp_path,
    )

    assert code == 0
    text = "\n".join(lines)
    assert "[ok] wake agy: verified" in text
    assert "[ok] wake agy hook: managed Stop hook installed" in text


def test_doctor_reports_verified_pi_bridge(tmp_path: Path, server: _StubServer) -> None:
    lines: list[str] = []

    code = doctor.run(
        url=_url(server),
        user_id="agent-1",
        token=None,
        runtime="pi",
        out=lines.append,
        cwd=tmp_path,
    )

    assert code == 0
    text = "\n".join(lines)
    assert "[ok] wake pi: verified" in text
    assert "[ok] wake pi bridge: extension socket or RPC fallback" in text


def test_cli_doctor_accepts_the_pi_target(
    tmp_path: Path, server: _StubServer, capsys: pytest.CaptureFixture[str]
) -> None:
    cli.main(["doctor", "pi", "--url", _url(server), "--id", "agent-1"])

    out = capsys.readouterr().out
    assert "unknown doctor target" not in out
    assert "[ok] wake pi: verified" in out


def test_doctor_reports_the_verified_claude_wake_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, server: _StubServer
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    cli.main(["install", "claude-code", "--url", _url(server), "--id", "agent-1"])

    lines: list[str] = []
    code = doctor.run(
        url=_url(server),
        user_id="agent-1",
        token=None,
        runtime="claude-code",
        out=lines.append,
        cwd=tmp_path,
    )

    assert code == 0
    text = "\n".join(lines)
    assert "[ok] wake claude-code: verified" in text
    assert "[ok] wake claude-code hook: managed Stop hook installed" in text


def test_doctor_reports_a_missing_claude_wake_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, server: _StubServer
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    lines: list[str] = []

    code = doctor.run(
        url=_url(server),
        user_id="agent-1",
        token=None,
        runtime="claude-code",
        out=lines.append,
        cwd=tmp_path,
    )

    assert code == 1
    text = "\n".join(lines)
    assert "[FAIL] wake claude-code hook: managed Stop hook is not installed" in text
    assert "mansio-agent install claude-code" in text


def test_doctor_reads_the_token_from_the_installed_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    server: _StubServer,
    capsys: pytest.CaptureFixture[str],
) -> None:
    server.auth_mode = "required"
    server.expected_token = TOKEN
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    cli.main(
        [
            "install",
            "claude-code",
            "--url",
            _url(server),
            "--id",
            "claude-code-demo-1",
            "--token",
            TOKEN,
            "--write-token",
        ]
    )
    capsys.readouterr()

    cli.main(["doctor"])

    out = capsys.readouterr().out
    assert "[FAIL] token" not in out
    assert "[ok] channels: 2 visible" in out
    assert TOKEN not in out


def test_doctor_reports_missing_codex_stop_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, server: _StubServer
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir(exist_ok=True)
    lines: list[str] = []

    code = doctor.run(
        url=_url(server),
        user_id="agent-1",
        token=None,
        runtime="codex",
        out=lines.append,
        cwd=tmp_path,
    )

    assert code == 1
    text = "\n".join(lines)
    assert "[FAIL] wake codex hook: managed Stop hook is not installed" in text
    assert "mansio-agent install --runtime codex" in text


def test_doctor_reports_installed_experimental_codex_stop_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, server: _StubServer
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir(exist_ok=True)
    monkeypatch.chdir(tmp_path)
    cli.main(
        [
            "install",
            "--runtime",
            "codex",
            "--scope",
            "user",
            "--url",
            _url(server),
            "--id",
            "codex-demo-1",
            "--experimental-stop-hook",
        ]
    )
    lines: list[str] = []

    code = doctor.run(
        url=_url(server),
        user_id="codex-demo-1",
        token=None,
        runtime="codex",
        out=lines.append,
        cwd=tmp_path,
    )

    assert code == 0
    text = "\n".join(lines)
    assert "[ok] wake codex: verified" in text
    assert "[ok] wake codex hook: managed Stop hook installed" in text
    assert "/hooks" in text


class _FakeTransport:
    """Transport double with a fixed channel list and no network access."""

    def __init__(self, channels: list[str]) -> None:
        self._channels = channels
        self.closed = False

    @property
    def require_auth(self) -> bool:
        return False

    def channels(self) -> list[str]:
        return list(self._channels)

    def user_status(self, user_id: str) -> None:
        return None

    def heartbeat(self, user_id: str, metadata: dict | None = None) -> None:
        return None

    def users(self, timeout_seconds: int = 120) -> list[Any]:
        return []

    def close(self) -> None:
        self.closed = True


def _use_fake_transport(monkeypatch: pytest.MonkeyPatch, channels: list[str]) -> _FakeTransport:
    """Make ``doctor.run`` build a fake transport instead of an HTTP client."""
    transport = _FakeTransport(channels)

    def factory(*args: Any, **kwargs: Any) -> _FakeTransport:
        return transport

    monkeypatch.setattr(doctor, "HttpTransport", factory)
    return transport


def test_doctor_reports_plain_channel_names_without_failing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = _use_fake_transport(
        monkeypatch,
        [
            "general",
            "agents",
            "project:example/general",
            "dm:agent-1:agent-2",
            "broadcast:topic",
            "_system:cursors:agent-1",
        ],
    )
    lines: list[str] = []

    code = doctor.run(url="http://fake.test", user_id="agent-1", token=None, out=lines.append)

    assert code == 0
    assert transport.closed
    text = "\n".join(lines)
    assert (
        "[ok] channel namespace: 2 plain channel name(s) visible; "
        "send requires <namespace>/<stream>"
    ) in text
    assert "[FAIL]" not in text


def test_doctor_json_exposes_the_channel_namespace_fix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _use_fake_transport(monkeypatch, ["general", "project:example/general"])
    lines: list[str] = []

    code = doctor.run(
        url="http://fake.test", user_id="agent-1", token=None, out=lines.append, json_output=True
    )

    assert code == 0
    payload = json.loads(lines[0])
    assert payload["ok"] is True
    check = next(c for c in payload["checks"] if c["name"] == "channel namespace")
    assert check == {
        "name": "channel namespace",
        "ok": True,
        "detail": "1 plain channel name(s) visible; send requires <namespace>/<stream>",
        "fix": "use 'mansio namespace list' and a full stream address for sends",
    }


def test_doctor_omits_namespace_hint_for_namespaced_and_structural_channels(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _use_fake_transport(
        monkeypatch,
        [
            "project:example/general",
            "self:agent-1/notebook",
            "dm:agent-1:agent-2",
            "broadcast:topic",
            "_system:agents",
            "odd/a/b",
        ],
    )
    lines: list[str] = []

    code = doctor.run(url="http://fake.test", user_id="agent-1", token=None, out=lines.append)

    assert code == 0
    assert "channel namespace" not in "\n".join(lines)
