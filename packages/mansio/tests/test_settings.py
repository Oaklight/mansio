"""Tests for the live settings store and runtime configuration view."""

from __future__ import annotations

import json
import logging
import os

import pytest
from mansio.settings import (
    AUDIT_LIMIT,
    DEFAULT_PRESENCE_TIMEOUT,
    ConfigField,
    RuntimeSettings,
    SettingsStore,
    SettingsUpdateError,
    validate_setting_value,
)


@pytest.mark.parametrize(
    ("key", "value", "expected"),
    [
        ("presence_timeout_seconds", 30, 30),
        ("presence_timeout_seconds", 3600, 3600),
        ("log_level", " debug ", "DEBUG"),
        ("log_level", "Error", "ERROR"),
    ],
)
def test_validate_setting_value(key, value, expected):
    assert validate_setting_value(key, value) == expected


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("presence_timeout_seconds", True),
        ("presence_timeout_seconds", "60"),
        ("presence_timeout_seconds", 29),
        ("presence_timeout_seconds", 3601),
        ("log_level", "TRACE"),
        ("log_level", 7),
        ("admin_port", 8741),
    ],
)
def test_validate_setting_value_rejects_bad_input(key, value):
    with pytest.raises(SettingsUpdateError):
        validate_setting_value(key, value)


def test_store_defaults_and_missing_file(tmp_path):
    store = SettingsStore(tmp_path / "missing.json")
    assert store.current("presence_timeout_seconds") == DEFAULT_PRESENCE_TIMEOUT
    assert store.source("presence_timeout_seconds") == "default"
    assert store.audit() == []


def test_store_writes_versioned_owner_only_file(tmp_path):
    path = tmp_path / "settings.json"
    store = SettingsStore(path)
    store.update_many({"presence_timeout_seconds": 90, "log_level": "warning"}, "admin")
    assert path.stat().st_mode & 0o777 == 0o600
    document = json.loads(path.read_text())
    assert document["version"] == 1
    assert document["values"] == {"presence_timeout_seconds": 90, "log_level": "WARNING"}
    assert document["audit"][0]["user"] == "admin"
    assert list(tmp_path.glob(".*.tmp")) == []


def test_store_reload_and_cap_audit(tmp_path):
    path = tmp_path / "settings.json"
    store = SettingsStore(path)
    for index in range(AUDIT_LIMIT + 5):
        store.update_many({"presence_timeout_seconds": 30 + index % 2}, "admin")
    reloaded = SettingsStore(path)
    assert len(reloaded.audit()) == AUDIT_LIMIT
    assert reloaded.current("presence_timeout_seconds") == store.current("presence_timeout_seconds")
    assert reloaded.source("presence_timeout_seconds") == "settings"


def test_store_ignores_unknown_version_and_values(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps(
            {
                "version": 99,
                "values": {"presence_timeout_seconds": 10, "admin_port": 1},
                "audit": [],
            }
        )
    )
    store = SettingsStore(path)
    assert store.current("presence_timeout_seconds") == DEFAULT_PRESENCE_TIMEOUT
    assert store.source("presence_timeout_seconds") == "default"


def test_default_log_level_application(monkeypatch):
    from mansio.settings import _apply_log_level

    applied = []

    class FakeLogger:
        def setLevel(self, level):
            applied.append(level)

    class FakeLogging:
        WARNING = logging.WARNING

        @staticmethod
        def getLogger():
            return FakeLogger()

    monkeypatch.setattr("mansio.settings.logging", FakeLogging)
    _apply_log_level("WARNING")
    assert applied == [logging.WARNING]


def test_runtime_cli_precedence_and_lock(tmp_path):
    store = SettingsStore(tmp_path / "settings.json")
    store.update_many({"presence_timeout_seconds": 90}, "admin")
    applied = []
    runtime = RuntimeSettings(
        store,
        cli_values={"log_level": "DEBUG"},
        apply_log_level=applied.append,
    )
    assert runtime.current("presence_timeout_seconds") == 90
    assert runtime.source("presence_timeout_seconds") == "settings"
    assert runtime.current("log_level") == "DEBUG"
    assert runtime.source("log_level") == "cli"

    with pytest.raises(SettingsUpdateError) as failure:
        runtime.update({"log_level": "INFO"}, "admin")
    assert failure.value.kind == "forbidden"
    with pytest.raises(SettingsUpdateError) as failure:
        runtime.update({"admin_port": 1}, "admin")
    assert failure.value.kind == "bad_request"

    snapshot = runtime.update({"presence_timeout_seconds": 120}, "admin")
    locked = next(field for field in snapshot.fields if field.key == "log_level")
    assert locked.editable is False
    assert locked.note == "Locked by the command line"
    assert locked.cli_hint == "mansio serve --log-level DEBUG"
    assert runtime.presence_timeout == 120
    assert applied == []


def test_runtime_apply_and_snapshot(tmp_path):
    applied = []
    store = SettingsStore(tmp_path / "settings.json")
    startup = [
        ConfigField(
            key="auth.admin_password",
            label="Admin password",
            value="<redacted>",
            source="cli",
            secret=True,
            restart_required=True,
            editable=False,
            group="Auth",
            cli_hint="mansio serve --admin-password <redacted>",
        )
    ]
    runtime = RuntimeSettings(store, startup_fields=startup, apply_log_level=applied.append)
    runtime.apply()
    assert applied == ["INFO"]
    runtime.update({"log_level": "ERROR"}, "admin")
    assert applied == ["INFO", "ERROR"]

    snapshot = runtime.snapshot()
    assert snapshot.fields[0].secret is True
    assert snapshot.fields[0].restart_required is True
    assert snapshot.settings_file == os.fspath(tmp_path / "settings.json")
    assert snapshot.audit[0].new == "ERROR"
    editable = {field.key: field for field in snapshot.fields if field.editable}
    assert set(editable) == {
        "presence_timeout_seconds",
        "log_level",
        "disable_legacy_cursor_mirror",
    }


def test_failed_write_leaves_the_live_values_unchanged(tmp_path, monkeypatch):
    store = SettingsStore(tmp_path / "settings.json")

    def fail() -> None:
        raise OSError("disk full")

    monkeypatch.setattr(store, "_write_locked", fail)
    with pytest.raises(OSError):
        store.update_many({"log_level": "DEBUG"}, "admin")

    assert store.current("log_level") == "INFO"
    assert store.source("log_level") == "default"
    assert store.audit() == []


def test_environment_seed_is_overridden_by_the_settings_file(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"version": 1, "values": {"log_level": "ERROR"}}))
    seeded = SettingsStore(path, env_values={"log_level": "DEBUG"})
    assert seeded.current("log_level") == "ERROR"
    assert seeded.source("log_level") == "settings"

    fresh = SettingsStore(tmp_path / "fresh.json", env_values={"log_level": "DEBUG"})
    assert fresh.current("log_level") == "DEBUG"
    assert fresh.source("log_level") == "env"


def test_write_persists_only_explicit_values(tmp_path):
    path = tmp_path / "settings.json"
    store = SettingsStore(path, env_values={"log_level": "DEBUG"})
    store.update_many({"presence_timeout_seconds": 180}, "admin")

    document = json.loads(path.read_text())
    assert document["values"] == {"presence_timeout_seconds": 180}

    restarted = SettingsStore(path, env_values={"log_level": "ERROR"})
    assert restarted.current("log_level") == "ERROR"
    assert restarted.source("log_level") == "env"
    assert restarted.current("presence_timeout_seconds") == 180
    assert restarted.source("presence_timeout_seconds") == "settings"
