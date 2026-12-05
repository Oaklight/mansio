"""``disable_legacy_cursor_mirror``: phase 2 of the cursor deprecation window.

Default behaviour mirrors every write to the legacy ``cursor_snapshot``
channel. With the switch on, writes touch only the table, reads still merge the
legacy snapshot, and deprovision still removes both stores.
"""

from __future__ import annotations

import http.client
import json
import threading
import time
import urllib.parse

import pytest
from mansio import MansioServer
from mansio.adapters.http import HttpAdapter
from mansio.authz import ChannelAuthorizer
from mansio.backends import MaildirBackend, MemoryBackend, SQLiteBackend
from mansio.bus import Bus
from mansio.operations import OperationContext
from mansio.operations import admin as admin_ops
from mansio.operations.cursors import get, put
from mansio.principal import Principal
from mansio.settings import RuntimeSettings, SettingsStore, validate_setting_value
from mansio.token_store import TokenStore
from mansio_core.contracts import CursorGetRequest, CursorPutRequest
from mansio_core.contracts.admin import DeprovisionRequest

A1, A2, A3 = "01a2-0001", "01a2-0002", "01a2-0003"
LEGACY = "_system:cursors:alice"


def _call(url, method, path, token, body=None, session=None):
    parsed = urllib.parse.urlparse(url)
    conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=5)
    headers = {"Authorization": f"Bearer {token}"}
    if session:
        headers["X-Mansio-Session"] = session
    raw = None
    if body is not None:
        raw = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    conn.request(method, path, body=raw, headers=headers)
    resp = conn.getresponse()
    data = json.loads(resp.read().decode() or "{}")
    conn.close()
    return resp.status, data


def _put(url, token, cursors, session=None):
    return _call(url, "PUT", "/v1/cursors", token, {"cursors": cursors}, session)


def _get(url, token, session=None):
    return _call(url, "GET", "/v1/cursors", token, None, session)


def _runtime(tmp_path, *, off: bool) -> RuntimeSettings:
    store = SettingsStore(tmp_path / "settings.json")
    if off:
        store.update_many({"disable_legacy_cursor_mirror": True}, "test")
    return RuntimeSettings(store)


def _backend(kind: str, tmp_path):
    if kind == "memory":
        return MemoryBackend()
    if kind == "sqlite":
        return SQLiteBackend(str(tmp_path / "c.db"))
    return MaildirBackend(str(tmp_path / "maildir"))


def _legacy(bus: Bus, channel: str = LEGACY) -> dict | None:
    msgs = bus.query(channel, limit=1, order="newest", msg_type="cursor_snapshot")
    return json.loads(msgs[0].payload) if msgs else None


@pytest.fixture(params=["memory", "sqlite"])
def tabled(request, tmp_path):
    bus = Bus(backend=_backend(request.param, tmp_path))
    yield bus
    bus.close()


def _ctx(bus: Bus, settings: RuntimeSettings | None, session_id: str | None = None):
    return OperationContext(
        bus=bus,
        authz=ChannelAuthorizer(bus),
        token_store=None,
        allow_unauthenticated=False,
        settings=settings,
        session_id=session_id,
    )


ALICE = Principal.user("alice")


class TestOperations:
    def test_default_mirrors(self, tabled, tmp_path) -> None:
        ctx = _ctx(tabled, _runtime(tmp_path, off=False))
        put(ctx, ALICE, CursorPutRequest(cursors={"general": A1}))
        assert _legacy(tabled) == {"general": A1}

    def test_no_settings_mirrors(self, tabled) -> None:
        put(_ctx(tabled, None), ALICE, CursorPutRequest(cursors={"general": A1}))
        assert _legacy(tabled) == {"general": A1}

    def test_switch_skips_the_publish_but_keeps_the_table(self, tabled, tmp_path) -> None:
        ctx = _ctx(tabled, _runtime(tmp_path, off=True))
        merged = put(ctx, ALICE, CursorPutRequest(cursors={"general": A2}))
        assert merged == {"general": A2}
        assert _legacy(tabled) is None
        assert tabled.get_cursors("alice", "") == {"general": A2}
        assert get(ctx, ALICE, CursorGetRequest()) == {"general": A2}

    def test_switch_skips_the_session_channel_too(self, tabled, tmp_path) -> None:
        ctx = _ctx(tabled, _runtime(tmp_path, off=True), session_id="s1")
        put(ctx, ALICE, CursorPutRequest(cursors={"general": A2}))
        assert _legacy(tabled, f"{LEGACY}:s1") is None

    def test_legacy_snapshot_is_still_merged_on_read(self, tabled, tmp_path) -> None:
        ctx = _ctx(tabled, _runtime(tmp_path, off=True))
        put(ctx, ALICE, CursorPutRequest(cursors={"general": A1, "dev": A3}))
        # An old client keeps writing the legacy channel after the switch.
        tabled.publish(
            LEGACY, "alice", "cursor_snapshot", json.dumps({"general": A3, "old-only": A2})
        )
        expected = {"general": A3, "dev": A3, "old-only": A2}
        assert get(ctx, ALICE, CursorGetRequest()) == expected
        # A later put returns the same merge and leaves the old snapshot alone.
        merged = put(ctx, ALICE, CursorPutRequest(cursors={"dev": A3}))
        assert merged == expected
        assert _legacy(tabled) == {"general": A3, "old-only": A2}

    def test_without_a_table_the_switch_cannot_drop_the_only_store(self, tmp_path) -> None:
        bus = Bus(backend=MaildirBackend(str(tmp_path / "maildir")))
        try:
            assert not bus.cursors_supported
            ctx = _ctx(bus, _runtime(tmp_path, off=True))
            put(ctx, ALICE, CursorPutRequest(cursors={"general": A2}))
            assert _legacy(bus) == {"general": A2}
            assert get(ctx, ALICE, CursorGetRequest()) == {"general": A2}
        finally:
            bus.close()

    def test_deprovision_still_removes_table_and_legacy_channel(self, tabled, tmp_path) -> None:
        store = TokenStore(str(tmp_path / "tokens.db"))
        store.create_token("alice", "alice", account_id="acct")
        ctx = OperationContext(
            bus=tabled,
            authz=ChannelAuthorizer(tabled),
            token_store=store,
            allow_unauthenticated=False,
            settings=_runtime(tmp_path, off=True),
        )
        put(ctx, ALICE, CursorPutRequest(cursors={"general": A2}))
        tabled.publish(LEGACY, "alice", "cursor_snapshot", json.dumps({"old": A1}))

        report = admin_ops.deprovision(ctx, Principal.admin(), DeprovisionRequest("alice"))

        assert report.cursor_rows_removed == 2
        assert tabled.get_cursors("alice", "") == {}
        assert LEGACY not in tabled.channels()


class TestSetting:
    def test_default_is_off(self, tmp_path) -> None:
        runtime = _runtime(tmp_path, off=False)
        assert runtime.disable_legacy_cursor_mirror is False
        assert runtime.source("disable_legacy_cursor_mirror") == "default"

    @pytest.mark.parametrize(("raw", "expected"), [(True, True), ("true", True), ("False", False)])
    def test_validation_accepts_booleans(self, raw, expected) -> None:
        assert validate_setting_value("disable_legacy_cursor_mirror", raw) is expected

    @pytest.mark.parametrize("raw", ["yes", 1, None])
    def test_validation_rejects_other_values(self, raw) -> None:
        with pytest.raises(Exception, match="true or false"):
            validate_setting_value("disable_legacy_cursor_mirror", raw)

    def test_env_tier_seeds_the_store(self, tmp_path) -> None:
        store = SettingsStore(
            tmp_path / "s.json", env_values={"disable_legacy_cursor_mirror": True}
        )
        runtime = RuntimeSettings(store)
        assert runtime.disable_legacy_cursor_mirror is True
        assert runtime.source("disable_legacy_cursor_mirror") == "env"

    def test_cli_flag_locks_the_switch(self, tmp_path) -> None:
        from mansio.cli import parse_args

        args = parse_args(["serve", "--disable-legacy-cursor-mirror"])
        assert args.config_sources["disable_legacy_cursor_mirror"] == "cli"
        absent = parse_args(["serve"])
        assert absent.config_sources["disable_legacy_cursor_mirror"] == "default"
        assert absent.disable_legacy_cursor_mirror is False

    def test_env_variable_is_parsed(self, monkeypatch) -> None:
        from mansio.cli import parse_args

        monkeypatch.setenv("MANSIO_DISABLE_LEGACY_CURSOR_MIRROR", "1")
        args = parse_args(["serve"])
        assert args.config_sources["disable_legacy_cursor_mirror"] == "env"
        assert args.disable_legacy_cursor_mirror is True

    def test_snapshot_shows_a_switch_not_a_number(self, tmp_path) -> None:
        runtime = _runtime(tmp_path, off=True)
        field = next(
            f for f in runtime.snapshot().fields if f.key == "disable_legacy_cursor_mirror"
        )
        assert (field.value, field.value_type) == ("true", "string")

    def test_live_update_flips_behaviour(self, tabled, tmp_path) -> None:
        runtime = _runtime(tmp_path, off=False)
        ctx = _ctx(tabled, runtime)
        put(ctx, ALICE, CursorPutRequest(cursors={"general": A1}))
        runtime.update({"disable_legacy_cursor_mirror": True}, "admin")
        put(ctx, ALICE, CursorPutRequest(cursors={"general": A2}))
        assert _legacy(tabled) == {"general": A1}
        assert get(ctx, ALICE, CursorGetRequest()) == {"general": A2}


@pytest.fixture(params=[False, True], ids=["mirror", "switch"])
def http_server(request, tmp_path):
    bus = Bus(backend=SQLiteBackend(str(tmp_path / "http.db")))
    store = TokenStore(str(tmp_path / "tokens.db"))
    adapter = HttpAdapter(
        host="127.0.0.1",
        port=0,
        token_store=store,
        settings=_runtime(tmp_path, off=request.param),
    )
    server = MansioServer(bus)
    server.add_adapter(adapter)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    time.sleep(0.3)
    host, port = adapter.address
    token = store.create_token(user_id="alice", label="alice")["token"]
    yield f"http://{host}:{port}", token, bus, request.param
    server.shutdown()
    bus.close()


class TestHttp:
    def test_put_get_round_trip_and_mirror_follow_the_switch(self, http_server) -> None:
        url, token, bus, off = http_server
        status, data = _put(url, token, {"general": A2}, session="s1")
        assert (status, data["cursors"]) == (200, {"general": A2})
        assert _get(url, token, session="s1")[1]["cursors"] == {"general": A2}
        assert _legacy(bus, f"{LEGACY}:s1") == (None if off else {"general": A2})

    def test_legacy_write_after_the_switch_is_still_read(self, http_server) -> None:
        url, token, bus, _off = http_server
        _put(url, token, {"general": A1}, session="s1")
        bus.publish(
            f"{LEGACY}:s1", "alice", "cursor_snapshot", json.dumps({"general": A3, "old": A2})
        )
        status, data = _get(url, token, "s1")
        assert (status, data["cursors"]) == (200, {"general": A3, "old": A2})
