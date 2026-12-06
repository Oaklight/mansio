"""Account Phase 3 slice 2b: quotas, denial mapping and the admin API."""

from __future__ import annotations

import gc
import json
import sqlite3
import threading
import time
import urllib.error
import urllib.request
import weakref
from concurrent.futures import ThreadPoolExecutor

import pytest
from conftest import create_project_namespace
from mansio._vendor.httpclient import Client as HttpClient
from mansio.admin.server import AdminServer
from mansio.authz import ChannelAuthorizer
from mansio.backends import MemoryBackend
from mansio.bus import Bus
from mansio.operations import OperationContext, OperationError
from mansio.operations import accounts as account_ops
from mansio.operations import channels as channel_ops
from mansio.operations import messages as message_ops
from mansio.principal import Principal
from mansio.quotas import QuotaExceeded
from mansio.token_store import TokenStore
from mansio_core.contracts import ChannelCreateRequest, ContractError, PublishRequest
from mansio_core.contracts.admin import ACCOUNT_QUOTA_KEYS, parse_account_quota

ACCOUNT = "acme"
USER = "agent-alice"


@pytest.fixture()
def store(tmp_path):
    return TokenStore(str(tmp_path / "tokens.db"))


@pytest.fixture()
def ctx(store):
    bus = Bus(backend=MemoryBackend())
    context = OperationContext(
        bus=bus,
        authz=ChannelAuthorizer(bus),
        token_store=store,
        allow_unauthenticated=False,
    )
    yield context
    bus.close()


@pytest.fixture(autouse=True)
def reset_denial_counters():
    """Keep per-process counters isolated between tests."""
    account_ops._DENIAL_AUDITS.clear()
    message_ops._PUBLISH_WINDOWS.clear()
    yield
    account_ops._DENIAL_AUDITS.clear()
    message_ops._PUBLISH_WINDOWS.clear()


def _set_quota(store: TokenStore, **limits) -> dict:
    outcome = store.set_account_quotas(ACCOUNT, limits)
    assert outcome is not None
    return outcome[0]


def _audit(bus: Bus) -> list:
    return bus.query("_system:audit", msg_type="account_quota_denied", limit=1000)


def _shared_count(store: TokenStore, account_id: str, now: float) -> int:
    """The shared window counter for the minute containing *now*."""
    row = (
        store._conn()
        .execute(
            "SELECT count FROM quota_windows WHERE account_id = ? AND quota = ? AND window = ?",
            (account_id, "max_publish_per_minute", int(now // 60)),
        )
        .fetchone()
    )
    return 0 if row is None else row["count"]


def _shared_unavailable(*_args, **_kwargs):
    raise sqlite3.OperationalError("database is locked")


def _publish(ctx: OperationContext, principal: Principal, channel: str = "broadcast:quota"):
    sender = principal.user_id or "_system"
    return message_ops.publish(
        ctx,
        principal,
        PublishRequest(channel=channel, sender=sender, msg_type="chat", payload="hello"),
    )


class TestTokenQuota:
    def test_n_plus_one_raises_and_rotation_is_exempt(self, store):
        entry = store.create_token(USER, account_id=ACCOUNT)
        _set_quota(store, max_tokens=1)

        with pytest.raises(QuotaExceeded) as failure:
            store.create_token("agent-bob", account_id=ACCOUNT)
        assert failure.value.account_id == ACCOUNT
        assert failure.value.quota == "max_tokens"
        assert (failure.value.limit, failure.value.current) == (1, 1)

        rotated = store.rotate_token(entry["id"])
        assert rotated is not None
        assert rotated["token"] != entry["token"]

    def test_rotate_missing_does_not_block_the_next_create(self, store):
        store.create_token(USER, account_id=ACCOUNT)
        assert store.rotate_token("does-not-exist") is None
        created = store.create_token("agent-bob", account_id=ACCOUNT)
        assert created["token"]

    def test_concurrent_creates_never_exceed_the_limit(self, store):
        store.create_token("agent-seed", account_id=ACCOUNT)
        _set_quota(store, max_tokens=8)

        def create(index: int) -> bool:
            try:
                store.create_token(f"agent-{index:02d}", account_id=ACCOUNT)
            except QuotaExceeded:
                return False
            return True

        with ThreadPoolExecutor(max_workers=8) as pool:
            outcomes = list(pool.map(create, range(24)))

        assert sum(outcomes) == 7
        assert len(store.list_tokens(ACCOUNT)) == 8

    def test_null_quota_is_unlimited(self, store):
        for index in range(6):
            store.create_token(f"agent-{index}", account_id=ACCOUNT)
        account = store.get_account(ACCOUNT)
        assert account is not None
        assert account["max_tokens"] is None


class TestOwnedChannelQuota:
    def test_exempt_namespaces_do_not_consume_plain_channel_capacity(self, ctx, store):
        store.create_token(USER, account_id=ACCOUNT)
        store.create_token("agent-bob", account_id=ACCOUNT)
        _set_quota(store, max_owned_channels=2)
        principal = Principal.user(USER, account_id=ACCOUNT)

        ctx.bus.create_channel("legacy:one", USER)
        namespace = create_project_namespace(ctx.bus, "quota", owner=USER)
        for channel in (
            "dm:agent-alice:agent-bob",
            "broadcast:ops",
            f"{namespace.name}/coordination",
        ):
            _publish(ctx, principal, channel)
            meta = ctx.bus.get_channel_meta(channel)
            assert meta is not None and meta.owner == USER

        ctx.bus.create_channel("legacy:two", USER)
        with pytest.raises(OperationError) as failure:
            channel_ops.create_channel(
                ctx, principal, ChannelCreateRequest(name="project:quota/extra")
            )
        assert failure.value.kind == "quota_exceeded"
        assert ctx.bus.get_channel_meta("project:quota/extra") is None

    def test_lowering_below_usage_keeps_existing_owned_channels(self, ctx, store):
        store.create_token(USER, account_id=ACCOUNT)
        principal = Principal.user(USER, account_id=ACCOUNT)
        ctx.bus.create_channel("legacy:one", USER)
        ctx.bus.create_channel("legacy:two", USER)
        _set_quota(store, max_owned_channels=1)
        create_project_namespace(ctx.bus, "quota", owner=USER)

        assert ctx.bus.get_channel_meta("legacy:one") is not None
        assert ctx.bus.get_channel_meta("legacy:two") is not None
        with pytest.raises(OperationError) as failure:
            channel_ops.create_channel(
                ctx, principal, ChannelCreateRequest(name="project:quota/tasks", type="queue")
            )
        assert failure.value.kind == "quota_exceeded"

    def test_supertoken_is_exempt(self, ctx, store):
        store.create_token(USER, account_id=ACCOUNT)
        _set_quota(store, max_owned_channels=0)
        create_project_namespace(ctx.bus, "quota", owner="agent-seed")
        for index in range(2):
            meta = channel_ops.create_channel(
                ctx,
                Principal.supertoken(),
                ChannelCreateRequest(name=f"project:quota/s{index}", owner="agent-seed"),
            )
            assert meta is not None


class TestPublishQuota:
    def test_window_denial_and_reset(self, ctx, store, monkeypatch):
        store.create_token(USER, account_id=ACCOUNT)
        _set_quota(store, max_publish_per_minute=2)
        monkeypatch.setattr(message_ops.time, "time", lambda: 1_000_000.0)
        principal = Principal.user(USER, account_id=ACCOUNT)

        _publish(ctx, principal)
        _publish(ctx, principal)
        with pytest.raises(OperationError) as failure:
            _publish(ctx, principal)
        assert failure.value.kind == "rate_limited"
        assert failure.value.retry_after == 60 - int(1_000_000 % 60)

        monkeypatch.setattr(message_ops.time, "time", lambda: 1_000_061.0)
        _publish(ctx, principal)

    def test_dm_counts_but_system_and_privileged_writes_are_exempt(self, ctx, store, monkeypatch):
        store.create_token(USER, account_id=ACCOUNT)
        _set_quota(store, max_publish_per_minute=1)
        monkeypatch.setattr(message_ops.time, "time", lambda: 2_000_000.0)
        principal = Principal.user(USER, account_id=ACCOUNT)

        assert message_ops._publish_limit(ctx, principal, "_system:audit") is None
        _publish(ctx, principal, "dm:agent-alice:agent-bob")
        with pytest.raises(OperationError) as failure:
            _publish(ctx, principal, "dm:agent-alice:agent-bob")
        assert failure.value.kind == "rate_limited"

        for _ in range(3):
            _publish(ctx, Principal.supertoken(), "broadcast:quota")

    def test_non_value_error_releases_the_reserved_slot(self, ctx, store, monkeypatch):
        store.create_token(USER, account_id=ACCOUNT)
        _set_quota(store, max_publish_per_minute=2)
        monkeypatch.setattr(message_ops.time, "time", lambda: 5_000_000.0)
        principal = Principal.user(USER, account_id=ACCOUNT)
        original_publish = ctx.bus.publish

        def fail(**_kwargs):
            raise RuntimeError("backend write failed")

        monkeypatch.setattr(ctx.bus, "publish", fail)
        with pytest.raises(RuntimeError):
            _publish(ctx, principal)
        assert _shared_count(store, ACCOUNT, 5_000_000.0) == 0

        monkeypatch.setattr(ctx.bus, "publish", original_publish)
        _publish(ctx, principal)
        assert _shared_count(store, ACCOUNT, 5_000_000.0) == 1

    def test_publish_windows_drop_dead_stores(self, tmp_path, monkeypatch):
        """The per-process fallback counter never keeps a dead store alive."""
        local_store = TokenStore(str(tmp_path / "window-owners.db"))
        local_store.create_token(USER, account_id=ACCOUNT)
        local_store.set_account_quotas(ACCOUNT, {"max_publish_per_minute": 1})
        monkeypatch.setattr(TokenStore, "reserve_quota_window", _shared_unavailable)
        bus = Bus(backend=MemoryBackend())
        context = OperationContext(
            bus=bus,
            authz=ChannelAuthorizer(bus),
            token_store=local_store,
            allow_unauthenticated=False,
        )
        _publish(context, Principal.user(USER, account_id=ACCOUNT))
        store_ref = weakref.ref(local_store)
        assert len(message_ops._PUBLISH_WINDOWS) == 1

        del context, bus, local_store
        gc.collect()
        assert store_ref() is None
        assert len(message_ops._PUBLISH_WINDOWS) == 0

    def test_http_publish_returns_429_with_retry_after(self, mansio_server, monkeypatch):
        url, token_store, _bus, _server = mansio_server
        entry = token_store.create_token(USER, account_id=ACCOUNT)
        token_store.set_account_quotas(ACCOUNT, {"max_publish_per_minute": 1})
        monkeypatch.setattr(message_ops.time, "time", lambda: 3_000_000.0)

        def publish_request():
            body = json.dumps(
                {
                    "channel": "broadcast:quota",
                    "sender": USER,
                    "msg_type": "chat",
                    "payload": "hello",
                }
            ).encode()
            request = urllib.request.Request(
                f"{url}/v1/publish",
                data=body,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {entry['token']}",
                },
                method="POST",
            )
            return urllib.request.urlopen(request)

        assert publish_request().status == 200
        with pytest.raises(urllib.error.HTTPError) as failure:
            publish_request()
        assert failure.value.code == 429
        assert failure.value.headers.get("Retry-After") == str(60 - int(3_000_000 % 60))


class TestDenialAudit:
    def test_burst_is_one_event_with_suppressed_count(self, ctx, store):
        store.create_token(USER, account_id=ACCOUNT)
        _set_quota(store, max_tokens=0)
        principal = Principal.user(USER, account_id=ACCOUNT)

        for _ in range(100):
            denial = QuotaExceeded(ACCOUNT, "max_tokens", 0, 0)
            account_ops.audit_quota_denial(
                ctx, principal, ACCOUNT, denial.quota, denial.detail("create_token")
            )
        account_ops.flush_quota_audits()

        events = _audit(ctx.bus)
        assert len(events) == 1
        event = events[0]
        payload = json.loads(event.payload)
        assert payload["event"] == "account_quota_denied"
        assert payload["detail"]["suppressed"] == 99
        assert payload["detail"]["quota"] == "max_tokens"
        assert event.metadata == {
            "audit_version": 1,
            "account_id": ACCOUNT,
            "event": "account_quota_denied",
        }
        assert "schema_version" not in event.metadata

    def test_spread_burst_waits_for_the_last_denial(self, ctx, store, monkeypatch):
        monkeypatch.setattr(account_ops, "AUDIT_FLUSH_DELAY", 0.02)
        store.create_token(USER, account_id=ACCOUNT)
        _set_quota(store, max_tokens=0)
        principal = Principal.user(USER, account_id=ACCOUNT)

        for _ in range(100):
            denial = QuotaExceeded(ACCOUNT, "max_tokens", 0, 0)
            account_ops.audit_quota_denial(
                ctx, principal, ACCOUNT, denial.quota, denial.detail("create_token")
            )
            time.sleep(0.001)

        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not _audit(ctx.bus):
            time.sleep(0.005)
        events = _audit(ctx.bus)
        assert len(events) == 1
        assert json.loads(events[0].payload)["detail"]["suppressed"] == 99

    def test_denial_during_in_flight_flush_is_carried(self, ctx, store, monkeypatch):
        store.create_token(USER, account_id=ACCOUNT)
        _set_quota(store, max_tokens=0)
        principal = Principal.user(USER, account_id=ACCOUNT)
        now = [time.time()]
        monkeypatch.setattr(account_ops.time, "time", lambda: now[0])
        monkeypatch.setattr(account_ops, "AUDIT_FLUSH_DELAY", 0.01)
        started = threading.Event()
        release = threading.Event()
        real_write = account_ops._write_audit

        def slow_write(*args, **kwargs):
            started.set()
            assert release.wait(2.0)
            return real_write(*args, **kwargs)

        monkeypatch.setattr(account_ops, "_write_audit", slow_write)
        denial = QuotaExceeded(ACCOUNT, "max_tokens", 0, 0)
        account_ops.audit_quota_denial(
            ctx, principal, ACCOUNT, denial.quota, denial.detail("create_token")
        )
        assert started.wait(2.0)
        for _ in range(2):
            account_ops.audit_quota_denial(
                ctx, principal, ACCOUNT, denial.quota, denial.detail("create_token")
            )
        release.set()

        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not _audit(ctx.bus):
            time.sleep(0.005)
        assert len(_audit(ctx.bus)) == 1

        now[0] += 61
        account_ops.audit_quota_denial(
            ctx, principal, ACCOUNT, denial.quota, denial.detail("create_token")
        )
        account_ops.flush_quota_audits()
        events = _audit(ctx.bus)
        assert len(events) == 2
        assert json.loads(events[1].payload)["detail"]["suppressed"] == 2

    def _wait_for_events(self, ctx, count: int, timeout: float = 3.0) -> list:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and len(_audit(ctx.bus)) < count:
            time.sleep(0.005)
        return _audit(ctx.bus)

    def test_carried_denials_flush_at_the_next_minute_without_a_later_denial(
        self, ctx, store, monkeypatch
    ):
        store.create_token(USER, account_id=ACCOUNT)
        _set_quota(store, max_tokens=0)
        principal = Principal.user(USER, account_id=ACCOUNT)
        monkeypatch.setattr(account_ops, "AUDIT_FLUSH_DELAY", 0.01)
        # Shrink the wait for the next wall-clock minute boundary.
        monkeypatch.setattr(account_ops, "_next_minute_deadline", lambda: time.monotonic() + 0.1)
        started = threading.Event()
        release = threading.Event()
        real_write = account_ops._write_audit

        def slow_write(*args, **kwargs):
            started.set()
            assert release.wait(2.0)
            return real_write(*args, **kwargs)

        monkeypatch.setattr(account_ops, "_write_audit", slow_write)
        denial = QuotaExceeded(ACCOUNT, "max_tokens", 0, 0)
        account_ops.audit_quota_denial(
            ctx, principal, ACCOUNT, denial.quota, denial.detail("create_token")
        )
        assert started.wait(2.0)
        for _ in range(2):
            account_ops.audit_quota_denial(
                ctx, principal, ACCOUNT, denial.quota, denial.detail("create_token")
            )
        monkeypatch.setattr(account_ops, "_write_audit", real_write)
        release.set()

        # No further denial: the two carried ones must still be reported.
        events = self._wait_for_events(ctx, 2)
        assert len(events) == 2
        assert json.loads(events[0].payload)["detail"]["suppressed"] == 0
        second = json.loads(events[1].payload)["detail"]
        assert second["suppressed"] == 1
        assert second["quota"] == "max_tokens"
        time.sleep(0.3)
        assert len(_audit(ctx.bus)) == 2

    def test_a_denial_after_the_minute_event_flushes_at_the_boundary(self, ctx, store, monkeypatch):
        store.create_token(USER, account_id=ACCOUNT)
        _set_quota(store, max_tokens=0)
        principal = Principal.user(USER, account_id=ACCOUNT)
        monkeypatch.setattr(account_ops, "_next_minute_deadline", lambda: time.monotonic() + 0.1)
        denial = QuotaExceeded(ACCOUNT, "max_tokens", 0, 0)
        account_ops.audit_quota_denial(
            ctx, principal, ACCOUNT, denial.quota, denial.detail("create_token")
        )
        account_ops.flush_quota_audits()
        assert len(_audit(ctx.bus)) == 1

        account_ops.audit_quota_denial(
            ctx, principal, ACCOUNT, denial.quota, denial.detail("create_token")
        )

        events = self._wait_for_events(ctx, 2)
        assert len(events) == 2
        assert json.loads(events[1].payload)["detail"]["suppressed"] == 0

    def test_carry_keeps_one_worker_and_the_state_is_pruned_afterwards(
        self, ctx, store, monkeypatch
    ):
        principal = Principal.user(USER, account_id=ACCOUNT)
        monkeypatch.setattr(account_ops, "_next_minute_deadline", lambda: time.monotonic() + 0.05)
        monkeypatch.setattr(account_ops, "DENIAL_AUDIT_TTL", 0.0)
        for _ in range(3):
            account_ops.audit_quota_denial(
                ctx, principal, ACCOUNT, "max_tokens", {"quota": "max_tokens"}
            )
            account_ops.flush_quota_audits()
        self._wait_for_events(ctx, 2)
        workers = [t for t in threading.enumerate() if t.name == "mansio-denial-audit"]
        assert len(workers) == 1
        # A later denial runs the pruner: fully reported states expire.
        time.sleep(0.2)
        account_ops.audit_quota_denial(ctx, principal, "other", "max_tokens", {})
        states = account_ops._DENIAL_AUDITS.get(ctx.bus, {})
        # Whatever remains for the account has nothing left to report.
        assert all(
            state.count == state.reported for key, state in states.items() if key[1] == ACCOUNT
        )

    def test_failed_rollover_publish_does_not_lose_the_reserved_denials(
        self, ctx, store, monkeypatch
    ):
        store.create_token(USER, account_id=ACCOUNT)
        _set_quota(store, max_tokens=0)
        principal = Principal.user(USER, account_id=ACCOUNT)
        denial = QuotaExceeded(ACCOUNT, "max_tokens", 0, 0)
        now = [4_000_000.0]
        monkeypatch.setattr(account_ops.time, "time", lambda: now[0])
        # Only the explicit flush below publishes; the worker stays out of it.
        monkeypatch.setattr(account_ops, "AUDIT_FLUSH_DELAY", 60.0)
        monkeypatch.setattr(account_ops, "_next_minute_deadline", lambda: time.monotonic() + 60.0)
        real_write = account_ops._write_audit

        def failing_write(*_args, **_kwargs):
            raise OSError("backend down")

        for _ in range(3):
            account_ops.audit_quota_denial(
                ctx, principal, ACCOUNT, denial.quota, denial.detail("create_token")
            )
        now[0] += 61
        monkeypatch.setattr(account_ops, "_write_audit", failing_write)
        # The minute rolls: the old window's three denials are reserved and the
        # publish fails. They must be given back to the new window.
        account_ops.audit_quota_denial(
            ctx, principal, ACCOUNT, denial.quota, denial.detail("create_token")
        )
        assert _audit(ctx.bus) == []

        monkeypatch.setattr(account_ops, "_write_audit", real_write)
        account_ops.flush_quota_audits()

        events = _audit(ctx.bus)
        reported = sum(json.loads(e.payload)["detail"]["suppressed"] + 1 for e in events)
        assert reported == 4

    def test_next_minute_deadline_lands_on_the_wall_clock_boundary(self, monkeypatch):
        monkeypatch.setattr(account_ops.time, "time", lambda: 120.0 + 15.0)
        monkeypatch.setattr(account_ops.time, "monotonic", lambda: 1000.0)
        assert account_ops._next_minute_deadline() == pytest.approx(1045.0)
        monkeypatch.setattr(account_ops.time, "time", lambda: 180.0)
        assert account_ops._next_minute_deadline() == pytest.approx(1060.0)

    def test_next_minute_flushes_pending_and_starts_a_new_window(self, ctx, store, monkeypatch):
        store.create_token(USER, account_id=ACCOUNT)
        _set_quota(store, max_tokens=0)
        principal = Principal.user(USER, account_id=ACCOUNT)
        denial = QuotaExceeded(ACCOUNT, "max_tokens", 0, 0)
        now = [4_000_000.0]
        monkeypatch.setattr(account_ops.time, "time", lambda: now[0])

        for _ in range(3):
            account_ops.audit_quota_denial(
                ctx, principal, ACCOUNT, denial.quota, denial.detail("create_token")
            )
        now[0] += 61
        account_ops.audit_quota_denial(
            ctx, principal, ACCOUNT, denial.quota, denial.detail("create_token")
        )

        events = _audit(ctx.bus)
        assert len(events) == 1
        assert json.loads(events[0].payload)["detail"]["suppressed"] == 2
        account_ops.flush_quota_audits()
        assert len(_audit(ctx.bus)) == 2

    def test_pending_states_are_bounded_and_expire(self, ctx, store, monkeypatch):
        principal = Principal.user(USER, account_id=ACCOUNT)
        monkeypatch.setattr(account_ops, "AUDIT_FLUSH_DELAY", 0.01)
        for index in range(10):
            account_ops.audit_quota_denial(
                ctx, principal, f"acct-{index:03d}", "max_tokens", {"quota": "max_tokens"}
            )
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and any(
            state.in_flight or state.count > state.reported
            for states in account_ops._DENIAL_AUDITS.values()
            for state in states.values()
        ):
            time.sleep(0.005)

        monkeypatch.setattr(account_ops, "MAX_PENDING_DENIAL_AUDITS", 3)
        account_ops.audit_quota_denial(
            ctx, principal, "trigger-acct", "max_tokens", {"quota": "max_tokens"}
        )
        assert sum(len(states) for states in account_ops._DENIAL_AUDITS.values()) <= 3
        account_ops.flush_quota_audits()

        for states in account_ops._DENIAL_AUDITS.values():
            for state in states.values():
                state.touched = 0.0
        monkeypatch.setattr(account_ops, "DENIAL_AUDIT_TTL", 0.0)
        account_ops.audit_quota_denial(
            ctx, principal, ACCOUNT, "max_tokens", {"quota": "max_tokens"}
        )
        assert set(account_ops._DENIAL_AUDITS.get(ctx.bus, {})) == {
            (account_ops.QUOTA_DENIED_EVENT, ACCOUNT, "max_tokens")
        }

    def test_pending_states_drop_dead_buses(self, store):
        bus = Bus(backend=MemoryBackend())
        context = OperationContext(
            bus=bus,
            authz=ChannelAuthorizer(bus),
            token_store=store,
            allow_unauthenticated=False,
        )
        account_ops.audit_quota_denial(
            context,
            Principal.user(USER, account_id=ACCOUNT),
            ACCOUNT,
            "max_tokens",
            {"quota": "max_tokens"},
        )
        bus_ref = weakref.ref(bus)
        assert len(account_ops._DENIAL_AUDITS) == 1

        del context, bus
        gc.collect()
        assert bus_ref() is None
        assert len(account_ops._DENIAL_AUDITS) == 0


@pytest.fixture()
def admin_api(tmp_path):
    store = TokenStore(str(tmp_path / "admin-tokens.db"))
    bus = Bus(backend=MemoryBackend())
    admin = AdminServer(bus, port=0, token_store=store)
    info = admin.start()
    http = HttpClient()
    try:
        yield info.url, store, bus, http
    finally:
        http.close()
        admin.stop()
        bus.close()


class TestAdminQuotaAPI:
    def test_set_quota_appears_in_get_and_writes_audit(self, admin_api):
        url, store, bus, http = admin_api
        store.create_token(USER, account_id=ACCOUNT)
        response = http.post(
            f"{url}/api/accounts/{ACCOUNT}/quota",
            json={"max_tokens": 1, "max_publish_per_minute": 2},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["changed"] is True
        assert body["account"]["max_tokens"] == 1
        assert body["before"]["max_tokens"] is None
        assert body["audit_event_id"]

        detail = http.get(f"{url}/api/accounts/{ACCOUNT}").json()["account"]
        assert (detail["max_tokens"], detail["max_publish_per_minute"]) == (1, 2)

        events = bus.query("_system:audit", msg_type="account_quota_set", limit=100)
        assert len(events) == 1
        payload = json.loads(events[0].payload)
        assert payload["detail"]["before"]["max_tokens"] is None
        assert payload["detail"]["after"]["max_tokens"] == 1
        assert events[0].metadata["audit_version"] == 1

    def test_account_list_carries_quota_fields(self, admin_api):
        url, store, _bus, http = admin_api
        store.create_token(USER, account_id=ACCOUNT)
        store.set_account_quotas(ACCOUNT, {"max_tokens": 4})
        accounts = http.get(f"{url}/api/accounts").json()["accounts"]
        row = next(account for account in accounts if account["account_id"] == ACCOUNT)
        assert set(ACCOUNT_QUOTA_KEYS) <= set(row)
        assert row["max_tokens"] == 4

    def test_rotate_missing_then_create_returns_201(self, admin_api):
        url, store, _bus, http = admin_api
        store.create_token(USER, account_id=ACCOUNT)
        assert http.post(f"{url}/api/tokens/does-not-exist/rotate", json={}).status_code == 404
        created = http.post(f"{url}/api/tokens", json={"user_id": USER})
        assert created.status_code == 201
        assert created.json()["token"]["token"]

    def test_validation_and_guards(self, admin_api):
        url, store, _bus, http = admin_api
        store.create_token(USER, account_id=ACCOUNT)
        path = f"{url}/api/accounts/{ACCOUNT}/quota"

        assert http.post(path, json={"max_tokens": -1}).status_code == 400
        assert http.post(path, json={"max_tokens": "many"}).status_code == 400
        assert http.post(path, json={"max_tokens": True}).status_code == 400
        assert http.post(path, json={"max_tokens": 1.5}).status_code == 400
        assert http.post(path, json={"other": 1}).status_code == 400
        assert (
            http.post(path, json={"max_tokens": 1}, headers={"Origin": "http://evil"}).status_code
            == 403
        )
        assert (
            http.post(f"{url}/api/accounts/ghost-acct/quota", json={"max_tokens": 1}).status_code
            == 404
        )

    def test_repeat_with_same_value_changes_nothing(self, admin_api):
        url, store, bus, http = admin_api
        store.create_token(USER, account_id=ACCOUNT)
        path = f"{url}/api/accounts/{ACCOUNT}/quota"
        assert http.post(path, json={"max_tokens": 1}).status_code == 200
        repeat = http.post(path, json={"max_tokens": 1})
        assert repeat.json()["changed"] is False
        events = bus.query("_system:audit", msg_type="account_quota_set", limit=100)
        assert len(events) == 1

    def test_lowering_below_usage_keeps_tokens(self, admin_api):
        url, store, _bus, http = admin_api
        store.create_token(USER, account_id=USER)
        store.create_token("agent-bob", account_id=USER)
        assert (
            http.post(f"{url}/api/accounts/{USER}/quota", json={"max_tokens": 1}).status_code == 200
        )

        assert len(store.list_tokens(USER)) == 2
        denied = http.post(f"{url}/api/tokens", json={"user_id": USER})
        assert denied.status_code == 403
        assert denied.json()["error"] == "Quota Exceeded"
        assert len(store.list_tokens(USER)) == 2

    def test_all_three_token_create_routes_map_quota_to_403(self, admin_api):
        url, store, _bus, http = admin_api
        entry = store.create_token(USER, account_id=USER)
        store.set_account_quotas(USER, {"max_tokens": 1})

        assert http.post(f"{url}/api/tokens", json={"user_id": USER}).status_code == 403
        assert (
            http.post(f"{url}/api/users/{USER}/tokens", json={"label": "second"}).status_code == 403
        )

        store.create_token("agent-new", account_id="agent-new")
        store.set_account_quotas("agent-new", {"max_tokens": 0})
        store.delete_token(store.list_user_tokens("agent-new")[0]["id"])
        assert http.post(f"{url}/api/users", json={"user_id": "agent-new"}).status_code == 403
        assert entry["token"]

    def test_admin_session_is_privileged_and_not_rate_limited(self, admin_api):
        url, store, _bus, http = admin_api
        store.create_token(USER, account_id=ACCOUNT)
        store.set_account_quotas(ACCOUNT, {"max_publish_per_minute": 1})

        body = {
            "channel": "broadcast:quota",
            "sender": USER,
            "msg_type": "chat",
            "payload": "hello",
        }
        assert http.post(f"{url}/api/messages", json=body).status_code == 200
        assert http.post(f"{url}/api/messages", json=body).status_code == 200


class TestErrorMappers:
    def test_both_adapters_send_retry_after(self):
        from mansio.adapters.routes._common import _operation_error
        from mansio.admin.routes import _shared

        err = OperationError("rate_limited", "slow down", retry_after=7)
        expected = (
            {"error": "Too Many Requests", "message": "slow down"},
            429,
            {"Retry-After": "7"},
        )
        assert _operation_error(err) == expected
        assert _shared.operation_error(err) == expected


class TestQuotaContract:
    def test_parse_only_changes_supplied_keys(self):
        dto = parse_account_quota({"max_tokens": 3}, ACCOUNT)
        assert dto.account_id == ACCOUNT
        assert dto.limits == {"max_tokens": 3}
        assert parse_account_quota({"max_tokens": None}, ACCOUNT).limits == {"max_tokens": None}
        with pytest.raises(ContractError):
            parse_account_quota({"max_tokens": -1}, ACCOUNT)
        for value in (True, 1.5, "3"):
            with pytest.raises(ContractError):
                parse_account_quota({"max_tokens": value}, ACCOUNT)
        with pytest.raises(ContractError):
            parse_account_quota({"other": 1}, ACCOUNT)
