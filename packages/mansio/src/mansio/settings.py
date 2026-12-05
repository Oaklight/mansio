"""Live, backend-agnostic settings for the mansio server.

Only a small allowlist is live-editable. The settings file is a versioned
JSON document written atomically with owner-only permissions. Explicit CLI
values lock a field: it stays visible with source ``cli`` but no admin
request may change it for the lifetime of the process.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

SETTINGS_VERSION = 1
DEFAULT_SETTINGS_FILE = "mansio-settings.json"
DEFAULT_PRESENCE_TIMEOUT = 120
MIN_PRESENCE_TIMEOUT = 30
MAX_PRESENCE_TIMEOUT = 3600
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")
EDITABLE_KEYS = ("presence_timeout_seconds", "log_level", "legacy_cursor_mirror")
AUDIT_LIMIT = 50

_DEFAULTS: dict[str, str | int | bool] = {
    "presence_timeout_seconds": DEFAULT_PRESENCE_TIMEOUT,
    "log_level": "INFO",
    "legacy_cursor_mirror": False,
}


# One accepted vocabulary for a boolean setting, shared by the environment,
# the settings file and the admin API.
_TRUE_WORDS = ("1", "true", "yes", "on")
_FALSE_WORDS = ("0", "false", "no", "off")

_FIELD_META = {
    "presence_timeout_seconds": ("Presence timeout (seconds)", "Backend"),
    "log_level": ("Log level", "Logging"),
    "legacy_cursor_mirror": ("Legacy cursor mirror", "Backend"),
}


def _cli_hint(key: str, value: str | int | bool) -> str:
    """A command line that reproduces *value*; empty when no flag can (switch off)."""
    flag = f"--{key.replace('_', '-')}"
    if isinstance(value, bool):
        return f"mansio serve {flag}" if value else ""
    return f"mansio serve {flag} {value}"


class SettingsUpdateError(ValueError):
    """A rejected settings update, carrying the operation error kind."""

    def __init__(
        self,
        kind: Literal["bad_request", "unauthorized", "forbidden", "not_found", "conflict"],
        message: str,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message


def validate_setting_value(key: str, value: Any) -> str | int | bool:
    """Validate and normalize one editable setting value.

    Args:
        key: Settings key from :data:`EDITABLE_KEYS`.
        value: Raw JSON value.

    Returns:
        Normalized value: ``int`` for timeouts, ``bool`` for switches,
        uppercase ``str`` otherwise.

    Raises:
        SettingsUpdateError: If the key or value is invalid.
    """
    if key not in EDITABLE_KEYS:
        raise SettingsUpdateError("bad_request", f"unknown or read-only setting '{key}'")
    if key == "legacy_cursor_mirror":
        if isinstance(value, str):
            word = value.strip().lower()
            if word in _TRUE_WORDS:
                return True
            if word in _FALSE_WORDS:
                return False
        elif isinstance(value, bool):
            return value
        raise SettingsUpdateError("bad_request", f"{key} must be true or false")
    if key == "presence_timeout_seconds":
        if isinstance(value, bool) or not isinstance(value, int):
            raise SettingsUpdateError("bad_request", "presence_timeout_seconds must be an integer")
        if not MIN_PRESENCE_TIMEOUT <= value <= MAX_PRESENCE_TIMEOUT:
            raise SettingsUpdateError(
                "bad_request",
                f"presence_timeout_seconds must be between {MIN_PRESENCE_TIMEOUT} and {MAX_PRESENCE_TIMEOUT}",
            )
        return value
    if not isinstance(value, str):
        raise SettingsUpdateError("bad_request", "log_level must be a string")
    normalized = value.strip().upper()
    if normalized not in LOG_LEVELS:
        raise SettingsUpdateError(
            "bad_request", f"log_level must be one of {', '.join(LOG_LEVELS)}"
        )
    return normalized


def _timestamp() -> str:
    """Return the current UTC time as a compact ISO-8601 string."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


@dataclass(frozen=True, slots=True)
class ConfigField:
    """One row of the effective configuration snapshot."""

    key: str
    label: str
    value: str
    source: str
    secret: bool
    restart_required: bool
    editable: bool
    group: str
    value_type: str = "string"
    cli_hint: str = ""
    note: str = ""


@dataclass(frozen=True, slots=True)
class ConfigAudit:
    """One capped audit entry for a live settings change."""

    key: str
    user: str
    timestamp: str
    old: str
    new: str


@dataclass(frozen=True, slots=True)
class ConfigSnapshot:
    """The complete admin configuration document assembled at startup."""

    fields: list[ConfigField]
    audit: list[ConfigAudit]
    settings_file: str


class SettingsStore:
    """Versioned JSON store for the live-editable settings allowlist."""

    def __init__(
        self,
        path: str | os.PathLike[str],
        *,
        env_values: Mapping[str, Any] | None = None,
    ) -> None:
        self._path = Path(path)
        self._lock = threading.RLock()
        self._values: dict[str, str | int | bool] = dict(_DEFAULTS)
        self._explicit: set[str] = set()
        self._env: set[str] = set()
        self._audit: list[dict[str, str]] = []
        self._load()
        for key, value in (env_values or {}).items():
            if key not in EDITABLE_KEYS or key in self._explicit:
                continue
            try:
                self._values[key] = validate_setting_value(key, value)
            except SettingsUpdateError:
                continue
            self._env.add(key)

    @property
    def path(self) -> str:
        """Filesystem path of the settings document."""
        return str(self._path)

    def _load(self) -> None:
        """Load a compatible document, falling back to defaults on bad input."""
        if not self._path.exists():
            return
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(raw, dict) or raw.get("version") != SETTINGS_VERSION:
            return
        values = raw.get("values", {})
        if isinstance(values, dict):
            for key, value in values.items():
                if key not in EDITABLE_KEYS:
                    continue
                try:
                    self._values[key] = validate_setting_value(key, value)
                except SettingsUpdateError:
                    continue
                self._explicit.add(key)
        audit = raw.get("audit", [])
        if isinstance(audit, list):
            for entry in audit[-AUDIT_LIMIT:]:
                if not isinstance(entry, dict):
                    continue
                self._audit.append(
                    {
                        "key": str(entry.get("key", "")),
                        "user": str(entry.get("user", "unknown")),
                        "timestamp": str(entry.get("timestamp", "")),
                        "old": str(entry.get("old", "")),
                        "new": str(entry.get("new", "")),
                    }
                )

    def current(self, key: str) -> str | int | bool:
        """Return the current value of *key*."""
        with self._lock:
            return self._values[key]

    def source(self, key: str) -> str:
        """Return ``settings``, ``env`` or ``default`` for *key*.

        A settings-file value wins over an environment seed; an update from
        the admin panel marks the key explicit and takes over as well.
        """
        with self._lock:
            if key in self._explicit:
                return "settings"
            return "env" if key in self._env else "default"

    def audit(self) -> list[dict[str, str]]:
        """Return a copy of the capped audit list."""
        with self._lock:
            return [dict(entry) for entry in self._audit]

    def update_many(self, values: Mapping[str, Any], user: str) -> dict[str, str | int | bool]:
        """Validate, persist and record one atomic settings update.

        Args:
            values: Mapping of setting keys to raw values.
            user: Admin user id or ``"admin-session"`` for the audit row.

        Returns:
            Mapping of changed keys to their normalized values.

        Raises:
            SettingsUpdateError: If any key or value is rejected.
        """
        normalized: dict[str, str | int | bool] = {}
        for key, value in values.items():
            normalized[key] = validate_setting_value(key, value)
        with self._lock:
            previous_values = dict(self._values)
            previous_explicit = set(self._explicit)
            previous_audit = list(self._audit)
            old_values = {key: self._values[key] for key in normalized}
            self._values.update(normalized)
            self._explicit.update(normalized)
            self._audit.extend(
                {
                    "key": key,
                    "user": user,
                    "timestamp": _timestamp(),
                    "old": str(old_values[key]),
                    "new": str(value),
                }
                for key, value in normalized.items()
            )
            self._audit = self._audit[-AUDIT_LIMIT:]
            try:
                self._write_locked()
            except OSError:
                self._values = previous_values
                self._explicit = previous_explicit
                self._audit = previous_audit
                raise
        return normalized

    def _write_locked(self) -> None:
        """Write the whole document atomically; caller holds ``_lock``."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temp_name = tempfile.mkstemp(
            prefix=f".{self._path.name}.", suffix=".tmp", dir=self._path.parent
        )
        try:
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(
                    {
                        "version": SETTINGS_VERSION,
                        # Persist only values an operator set. Writing the
                        # whole map would freeze env seeds and defaults into
                        # the file, and the next start would then report them
                        # as explicit "settings" values.
                        "values": {key: self._values[key] for key in self._explicit},
                        "audit": self._audit,
                    },
                    handle,
                    indent=2,
                    sort_keys=True,
                )
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_name, self._path)
            os.chmod(self._path, 0o600)
        except BaseException:
            if os.path.exists(temp_name):
                os.unlink(temp_name)
            raise


def _apply_log_level(level: str) -> None:
    """Apply a log level to the root logger immediately."""
    logging.getLogger().setLevel(getattr(logging, level))


class RuntimeSettings:
    """Current setting values plus the immutable startup-field snapshot."""

    def __init__(
        self,
        store: SettingsStore,
        *,
        startup_fields: list[ConfigField] | None = None,
        cli_values: Mapping[str, Any] | None = None,
        apply_log_level: Callable[[str], None] | None = None,
    ) -> None:
        self.store = store
        self._startup_fields = list(startup_fields or [])
        self._cli_values: dict[str, str | int | bool] = {}
        for key, raw in (cli_values or {}).items():
            self._cli_values[key] = validate_setting_value(key, raw)
        self._apply_log_level = apply_log_level or _apply_log_level
        self._lock = threading.RLock()

    def current(self, key: str) -> str | int | bool:
        """Return the effective value of *key*, including CLI overrides."""
        if key in self._cli_values:
            return self._cli_values[key]
        return self.store.current(key)

    def source(self, key: str) -> str:
        """Return the effective source of *key*."""
        return "cli" if key in self._cli_values else self.store.source(key)

    @property
    def presence_timeout(self) -> int:
        """Effective presence roster TTL in seconds."""
        return int(self.current("presence_timeout_seconds"))

    @property
    def legacy_cursor_mirror(self) -> bool:
        """Whether cursor writes also mirror to the legacy ``cursor_snapshot`` channel."""
        return self.current("legacy_cursor_mirror") is True

    @property
    def log_level(self) -> str:
        """Effective root logger level."""
        return str(self.current("log_level"))

    def apply(self) -> None:
        """Apply the effective log level to the server's root logger."""
        self._apply_log_level(self.log_level)

    def snapshot(self) -> ConfigSnapshot:
        """Build a fresh snapshot for the admin API."""
        fields = list(self._startup_fields)
        for key in EDITABLE_KEYS:
            value = self.current(key)
            source = self.source(key)
            editable = source != "cli"
            is_switch = isinstance(value, bool)
            if is_switch:
                value_type = "boolean"
            elif isinstance(value, int):
                value_type = "number"
            else:
                value_type = "string"
            label, group = _FIELD_META[key]
            fields.append(
                ConfigField(
                    key=key,
                    label=label,
                    value=str(value).lower() if is_switch else str(value),
                    source=source,
                    secret=False,
                    restart_required=False,
                    editable=editable,
                    group=group,
                    value_type=value_type,
                    cli_hint=_cli_hint(key, value),
                    note="Locked by the command line" if not editable else "",
                )
            )
        audit = [
            ConfigAudit(
                key=entry["key"],
                user=entry["user"],
                timestamp=entry["timestamp"],
                old=entry["old"],
                new=entry["new"],
            )
            for entry in self.store.audit()
        ]
        return ConfigSnapshot(fields=fields, audit=audit, settings_file=self.store.path)

    def update(self, values: Mapping[str, Any], user: str) -> ConfigSnapshot:
        """Validate and apply a live settings patch.

        Args:
            values: Mapping of setting keys to raw values.
            user: Audit identity for the admin session.

        Returns:
            Refreshed configuration snapshot.

        Raises:
            SettingsUpdateError: If a key is unknown, CLI-locked or invalid.
        """
        for key in values:
            if key not in EDITABLE_KEYS:
                raise SettingsUpdateError("bad_request", f"unknown or read-only setting '{key}'")
            if key in self._cli_values:
                raise SettingsUpdateError("forbidden", f"{key} is locked by the command line")
        with self._lock:
            normalized = self.store.update_many(values, user)
            if "log_level" in normalized:
                self._apply_log_level(str(normalized["log_level"]))
        return self.snapshot()
