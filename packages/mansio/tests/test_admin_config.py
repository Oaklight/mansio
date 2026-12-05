"""Config snapshot, live settings and admin config route tests."""

from __future__ import annotations

import json
from dataclasses import asdict
from typing import cast

import pytest
from mansio._vendor.httpclient import Client as HttpClient
from mansio.admin.server import AdminServer
from mansio.authz import ChannelAuthorizer
from mansio.backends import MemoryBackend
from mansio.bus import Bus
from mansio.cli import (
    _build_startup_fields,
    _create_runtime_settings,
    _resolve_admin_auth,
    parse_args,
)
from mansio.operations import OperationContext, OperationError
from mansio.operations import admin as admin_ops
from mansio.operations import presence as presence_ops
from mansio.principal import Principal
from mansio.settings import RuntimeSettings, SettingsStore
from mansio_core.contracts import PresenceListRequest
from mansio_core.contracts.admin import AdminConfigUpdate
from mansio_core.types import UserPresence


class _FakeBus:
    def __init__(self) -> None:
        self.timeouts: list[int] = []

    def users(self, timeout_seconds: int = 120) -> list[UserPresence]:
        self.timeouts.append(timeout_seconds)
        return []


class _FakeAuthz:
    pass


class _RecordingLogger:
    def error(self, *args, **kwargs):
        pass

    def warning(self, *args, **kwargs):
        pass


def _operations(bus, runtime):
    return OperationContext(
        bus=bus,
        authz=cast(ChannelAuthorizer, _FakeAuthz()),
        token_store=None,
        allow_unauthenticated=False,
        settings=runtime,
    )


def _runtime(tmp_path, **cli_values):
    return RuntimeSettings(
        SettingsStore(tmp_path / "settings.json"),
        cli_values=cli_values,
        apply_log_level=lambda _level: None,
    )


@pytest.fixture()
def admin_api(tmp_path):
    """Start an authenticated AdminServer with live settings."""
    bus = Bus(backend=MemoryBackend())
    runtime = _runtime(tmp_path)
    server = AdminServer(bus, port=0, auth_password="secret123", settings=runtime)
    info = server.start()
    http = HttpClient()
    try:
        login = http.post(f"{info.url}/api/login", json={"password": "secret123"})
        assert login.status_code == 200
        yield info.url, runtime, http
    finally:
        http.close()
        server.stop()
        bus.close()


class TestConfigOperations:
    def test_snapshot_is_admin_only(self, tmp_path):
        ctx = _operations(_FakeBus(), _runtime(tmp_path))
        with pytest.raises(OperationError) as failure:
            admin_ops.config_snapshot(ctx, Principal.user("alice"))
        assert failure.value.kind == "forbidden"

    def test_update_rejects_readonly_unknown_and_invalid(self, tmp_path):
        ctx = _operations(_FakeBus(), _runtime(tmp_path, log_level="DEBUG"))
        for values, kind in (
            ({"admin_port": 1}, "bad_request"),
            ({"log_level": "INFO"}, "forbidden"),
            ({"presence_timeout_seconds": 5}, "bad_request"),
        ):
            with pytest.raises(OperationError) as failure:
                admin_ops.update_config(ctx, Principal.admin(), AdminConfigUpdate(values))
            assert failure.value.kind == kind

    def test_live_timeout_resolves_in_admin_and_presence_ops(self, tmp_path):
        bus = _FakeBus()
        ctx = _operations(bus, _runtime(tmp_path))
        admin_ops.update_config(
            ctx, Principal.admin(), AdminConfigUpdate({"presence_timeout_seconds": 240})
        )
        admin_ops.presence_map(ctx, Principal.admin())
        presence_ops.list_presence(ctx, Principal.admin(), PresenceListRequest())
        assert bus.timeouts == [240, 240]

        assert PresenceListRequest().timeout is None
        assert PresenceListRequest(timeout=45).timeout == 45

    def test_cli_locked_timeout_is_ignored_by_settings_file(self, tmp_path):
        path = tmp_path / "settings.json"
        path.write_text(
            json.dumps(
                {
                    "version": 1,
                    "values": {"presence_timeout_seconds": 300},
                    "audit": [],
                }
            )
        )
        runtime = RuntimeSettings(
            SettingsStore(path),
            cli_values={"presence_timeout_seconds": 60},
            apply_log_level=lambda _level: None,
        )
        assert runtime.presence_timeout == 60
        assert runtime.source("presence_timeout_seconds") == "cli"


class TestConfigCliComposition:
    def test_startup_fields_redact_password_and_url_credentials(self):
        args = parse_args(
            [
                "serve",
                "--nats",
                "nats://user:password@example.example:4222",
                "--admin-password",
                "hunter2-super-secret",
                "--admin-port",
                "9001",
            ]
        )
        _resolve_admin_auth(args, _RecordingLogger())
        fields = _build_startup_fields(args, "hunter2-super-secret")
        document = json.dumps([asdict(field) for field in fields])
        assert "hunter2-super-secret" not in document
        assert "user:password@example.example" not in document
        password = next(field for field in fields if field.key == "auth.admin_password")
        assert password.value == "<redacted>"
        assert password.secret is True
        assert password.cli_hint == "mansio serve --admin-password <redacted>"
        backend = next(field for field in fields if field.key == "backend.path")
        assert backend.value == "nats://<redacted>@example.example:4222"
        listen = next(field for field in fields if field.key == "admin.listen")
        assert listen.value.endswith(":9001")
        assert listen.source == "cli"

    def test_settings_file_and_cli_precedence(self, tmp_path):
        path = tmp_path / "settings.json"
        args = parse_args(
            [
                "serve",
                "--settings-file",
                str(path),
                "--log-level",
                "DEBUG",
                "--presence-timeout-seconds",
                "75",
            ]
        )
        runtime = _create_runtime_settings(args, None)
        assert runtime.store.path == str(path)
        assert runtime.source("log_level") == "cli"
        assert runtime.source("presence_timeout_seconds") == "cli"
        assert runtime.log_level == "DEBUG"
        assert runtime.presence_timeout == 75
        path.write_text(json.dumps({"version": 1, "values": {"log_level": "ERROR"}, "audit": []}))
        assert runtime.log_level == "DEBUG"

    def test_environment_sources_and_admin_password(self, monkeypatch):
        monkeypatch.setenv("MANSIO_LOG_LEVEL", "warning")
        monkeypatch.setenv("MANSIO_ADMIN_PASSWORD", "env-password")
        monkeypatch.setenv("MANSIO_ADMIN_PORT", "8765")
        args = parse_args(["serve"])
        assert args.log_level == "WARNING"
        assert args.admin_port == 8765
        assert args.config_sources["log_level"] == "env"
        assert args.config_sources["admin_port"] == "env"
        host, password = _resolve_admin_auth(args, _RecordingLogger())
        assert password == "env-password"
        assert args.config_sources["admin_password"] == "env"
        fields = _build_startup_fields(args, password)
        password_field = next(field for field in fields if field.key == "auth.admin_password")
        assert password_field.source == "env"
        assert password_field.value == "<redacted>"
        assert host == "127.0.0.1"

        explicit = parse_args(["serve", "--log-level", "INFO", "--admin-port", "8741"])
        assert explicit.log_level == "INFO"
        assert explicit.admin_port == 8741
        assert explicit.config_sources["log_level"] == "cli"
        assert explicit.config_sources["admin_port"] == "cli"

    def test_short_and_abbreviated_flags_count_as_explicit(self, monkeypatch):
        monkeypatch.setenv("MANSIO_DB", "/env.db")
        monkeypatch.setenv("MANSIO_LOG_LEVEL", "ERROR")

        short = parse_args(["serve", "-d", "/cli.db"])
        assert short.db == "/cli.db"
        assert short.config_sources["db"] == "cli"

        abbreviated = parse_args(["serve", "--log", "DEBUG"])
        assert abbreviated.log_level == "DEBUG"
        assert abbreviated.config_sources["log_level"] == "cli"

        timeout = parse_args(["serve", "--presence-timeout", "90"])
        assert timeout.presence_timeout_seconds == 90
        assert timeout.config_sources["presence_timeout_seconds"] == "cli"

    def test_environment_log_level_is_effective_until_a_file_value(self, monkeypatch, tmp_path):
        monkeypatch.setenv("MANSIO_LOG_LEVEL", "DEBUG")
        empty = tmp_path / "empty.json"
        args = parse_args(["serve", "--settings-file", str(empty)])
        runtime = _create_runtime_settings(args, None)
        assert runtime.log_level == "DEBUG"
        assert runtime.source("log_level") == "env"
        field = next(item for item in runtime.snapshot().fields if item.key == "log_level")
        assert field.editable is True
        assert field.source == "env"

        seeded = tmp_path / "seeded.json"
        seeded.write_text(json.dumps({"version": 1, "values": {"log_level": "ERROR"}}))
        args = parse_args(["serve", "--settings-file", str(seeded)])
        runtime = _create_runtime_settings(args, None)
        assert runtime.log_level == "ERROR"
        assert runtime.source("log_level") == "settings"

    def test_out_of_range_presence_timeout_is_a_usage_error(self):
        with pytest.raises(SystemExit):
            parse_args(["serve", "--presence-timeout-seconds", "5"])


class TestAdminConfigRoutes:
    def test_get_requires_session(self, admin_api):
        url, _runtime, _http = admin_api
        anonymous = HttpClient()
        try:
            assert anonymous.get(f"{url}/api/config").status_code == 401
        finally:
            anonymous.close()

    def test_get_returns_typed_snapshot(self, admin_api):
        url, _runtime, http = admin_api
        response = http.get(f"{url}/api/config")
        assert response.status_code == 200
        document = response.json()
        assert document["settings_file"].endswith("settings.json")
        keys = {field["key"] for field in document["fields"]}
        assert {"presence_timeout_seconds", "log_level"} <= keys
        assert document["audit"] == []

    def test_patch_gate_and_validation(self, admin_api):
        url, _runtime, http = admin_api
        headers = {"X-Mansio-Admin-Action": "config"}
        assert (
            http.patch(f"{url}/api/config", json={"values": {"log_level": "INFO"}}).status_code
            == 403
        )
        assert (
            http.patch(
                f"{url}/api/config",
                json={"values": {"log_level": "INFO"}},
                headers={**headers, "Origin": "http://evil.example"},
            ).status_code
            == 403
        )
        assert (
            http.patch(
                f"{url}/api/config",
                json={"values": {"admin_port": 1}},
                headers=headers,
            ).status_code
            == 400
        )
        assert (
            http.patch(
                f"{url}/api/config",
                json={"values": {"presence_timeout_seconds": 10}},
                headers=headers,
            ).status_code
            == 400
        )

    def test_patch_applies_live_settings(self, admin_api, tmp_path):
        url, runtime, http = admin_api
        response = http.patch(
            f"{url}/api/config",
            json={"values": {"presence_timeout_seconds": 180, "log_level": "WARNING"}},
            headers={
                "X-Mansio-Admin-Action": "config",
                "Origin": url.replace("127.0.0.1", "127.0.0.1"),
            },
        )
        assert response.status_code == 200
        document = response.json()
        assert runtime.presence_timeout == 180
        assert runtime.log_level == "WARNING"
        assert len(document["audit"]) == 2
        assert all(entry["user"] for entry in document["audit"])
        saved = json.loads((tmp_path / "settings.json").read_text())
        assert saved["values"]["log_level"] == "WARNING"

    def test_patch_boolean_setting_persists_and_flips_runtime(self, admin_api, tmp_path):
        url, runtime, http = admin_api
        before = http.get(f"{url}/api/config").json()
        before_field = next(
            field for field in before["fields"] if field["key"] == "legacy_cursor_mirror"
        )
        assert (before_field["value"], before_field["value_type"]) == ("false", "boolean")

        response = http.patch(
            f"{url}/api/config",
            json={"values": {"legacy_cursor_mirror": True}},
            headers={"X-Mansio-Admin-Action": "config", "Origin": url},
        )

        assert response.status_code == 200
        after_field = next(
            field for field in response.json()["fields"] if field["key"] == "legacy_cursor_mirror"
        )
        assert (after_field["value"], after_field["value_type"]) == ("true", "boolean")
        assert runtime.legacy_cursor_mirror is True
        saved = json.loads((tmp_path / "settings.json").read_text())
        assert saved["values"]["legacy_cursor_mirror"] is True

    def test_patch_rejects_cli_locked_field(self, tmp_path):
        bus = Bus(backend=MemoryBackend())
        runtime = _runtime(tmp_path, log_level="DEBUG")
        server = AdminServer(bus, port=0, auth_password="secret123", settings=runtime)
        info = server.start()
        http = HttpClient()
        try:
            assert (
                http.post(f"{info.url}/api/login", json={"password": "secret123"}).status_code
                == 200
            )
            response = http.patch(
                f"{info.url}/api/config",
                json={"values": {"log_level": "INFO"}},
                headers={"X-Mansio-Admin-Action": "config"},
            )
            assert response.status_code == 403
        finally:
            http.close()
            server.stop()
            bus.close()
