"""``max_publish_per_minute`` is one limit for every process sharing the token DB."""

from __future__ import annotations

import subprocess
import sys
import textwrap
from concurrent.futures import ThreadPoolExecutor

import pytest
from mansio.authz import ChannelAuthorizer
from mansio.backends import MemoryBackend
from mansio.bus import Bus
from mansio.operations import OperationContext, OperationError
from mansio.operations import messages as message_ops
from mansio.principal import Principal
from mansio.token_store import TokenStore
from mansio_core.contracts import PublishRequest

ACCOUNT = "acct-x"
USER = "agent-x"
QUOTA = "max_publish_per_minute"
NOW = 6_000_000.0


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch):
    monkeypatch.setattr(message_ops.time, "time", lambda: NOW)


@pytest.fixture()
def db(tmp_path) -> str:
    path = str(tmp_path / "shared.db")
    TokenStore(path).create_token(USER, account_id=ACCOUNT)
    return path


def _ctx(db: str, limit: int | None = None) -> OperationContext:
    """One 'process': its own TokenStore object and its own Bus, one database file."""
    store = TokenStore(db)
    if limit is not None:
        store.set_account_quotas(ACCOUNT, {QUOTA: limit})
    bus = Bus(backend=MemoryBackend())
    return OperationContext(
        bus=bus, authz=ChannelAuthorizer(bus), token_store=store, allow_unauthenticated=False
    )


def _publish(ctx: OperationContext) -> None:
    message_ops.publish(
        ctx,
        Principal.user(USER, account_id=ACCOUNT),
        PublishRequest(channel="general", sender=USER, msg_type="chat", payload="x"),
    )


def _try(ctx: OperationContext) -> bool:
    try:
        _publish(ctx)
    except OperationError as err:
        assert err.kind == "rate_limited"
        return False
    return True


def _count(db: str, window: int = int(NOW // 60)) -> int:
    row = (
        TokenStore(db)
        ._conn()
        .execute(
            "SELECT count FROM quota_windows WHERE account_id = ? AND quota = ? AND window = ?",
            (ACCOUNT, QUOTA, window),
        )
        .fetchone()
    )
    return 0 if row is None else row["count"]


class TestSharedWindow:
    def test_two_stores_on_one_file_share_one_limit(self, db):
        first, second = _ctx(db, limit=3), _ctx(db)
        assert [_try(first), _try(second), _try(first)] == [True, True, True]
        assert not _try(second)
        assert not _try(first)
        assert _count(db) == 3

    def test_denial_is_a_429_with_retry_after(self, db):
        first, second = _ctx(db, limit=1), _ctx(db)
        _publish(first)
        with pytest.raises(OperationError) as failure:
            _publish(second)
        assert failure.value.kind == "rate_limited"
        assert failure.value.retry_after == 60 - int(NOW % 60)

    def test_next_minute_starts_a_fresh_window(self, db, monkeypatch):
        first, second = _ctx(db, limit=1), _ctx(db)
        _publish(first)
        assert not _try(second)
        monkeypatch.setattr(message_ops.time, "time", lambda: NOW + 61)
        assert _try(second)

    def test_a_failed_publish_gives_the_slot_back_to_every_process(self, db, monkeypatch):
        first, second = _ctx(db, limit=1), _ctx(db)

        def boom(**_kwargs):
            raise RuntimeError("backend write failed")

        monkeypatch.setattr(first.bus, "publish", boom)
        with pytest.raises(RuntimeError):
            _publish(first)
        assert _count(db) == 0
        assert _try(second)

    def test_release_never_goes_below_zero(self, db):
        store = TokenStore(db)
        store.release_quota_window(ACCOUNT, QUOTA, 1)
        assert store.reserve_quota_window(ACCOUNT, QUOTA, 1, 1)
        store.release_quota_window(ACCOUNT, QUOTA, 1)
        store.release_quota_window(ACCOUNT, QUOTA, 1)
        assert _count(db, 1) == 0

    def test_a_zero_limit_denies_everything(self, db):
        assert not TokenStore(db).reserve_quota_window(ACCOUNT, QUOTA, 1, 0)

    def test_windows_are_per_account_and_per_quota(self, db):
        store = TokenStore(db)
        assert store.reserve_quota_window("a", QUOTA, 1, 1)
        assert not store.reserve_quota_window("a", QUOTA, 1, 1)
        assert store.reserve_quota_window("b", QUOTA, 1, 1)
        assert store.reserve_quota_window("a", "other", 1, 1)

    def test_old_windows_are_pruned_and_the_current_one_kept(self, db):
        store = TokenStore(db)
        for window in (1, 2, 3):
            store.reserve_quota_window(ACCOUNT, QUOTA, window, 5)
        assert store.prune_quota_windows(3) == 2
        assert _count(db, 3) == 1
        assert _count(db, 1) == 0

    def test_publish_prunes_old_windows_on_its_interval(self, db, monkeypatch):
        monkeypatch.setattr(message_ops, "_next_shared_prune", 0.0)
        store = TokenStore(db)
        store.reserve_quota_window(ACCOUNT, QUOTA, 1, 5)
        _publish(_ctx(db, limit=5))
        assert _count(db, 1) == 0
        assert _count(db) == 1


class TestDenialAudit:
    def test_denials_over_the_shared_window_still_coalesce_into_one_event(self, db):
        import json

        from mansio.operations import accounts as account_ops

        ctx = _ctx(db, limit=1)
        _publish(ctx)
        assert [_try(ctx) for _ in range(5)] == [False] * 5
        account_ops.flush_quota_audits()

        events = ctx.bus.query("_system:audit", msg_type="account_quota_denied", limit=10)
        assert len(events) == 1
        detail = json.loads(events[0].payload)["detail"]
        assert detail["quota"] == QUOTA
        assert detail["suppressed"] == 4


class TestConcurrency:
    def test_threads_over_two_stores_never_exceed_the_limit(self, db):
        contexts = [_ctx(db, limit=10), _ctx(db)]
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda i: _try(contexts[i % 2]), range(60)))
        assert sum(results) == 10
        assert _count(db) == 10

    def test_separate_processes_never_exceed_the_limit(self, db):
        TokenStore(db).set_account_quotas(ACCOUNT, {QUOTA: 12})
        script = textwrap.dedent(
            """
            import sys
            from mansio.token_store import TokenStore
            store = TokenStore(sys.argv[1])
            taken = sum(
                store.reserve_quota_window(sys.argv[2], sys.argv[3], int(sys.argv[4]), 12)
                for _ in range(15)
            )
            print(taken)
            """
        )
        args = [sys.executable, "-I", "-c", script, db, ACCOUNT, QUOTA, str(int(NOW // 60))]
        procs = [
            subprocess.Popen(args, stdout=subprocess.PIPE, text=True)  # noqa: S603
            for _ in range(4)
        ]
        taken = [int(p.communicate(timeout=60)[0]) for p in procs]
        assert sum(taken) == 12
        assert _count(db) == 12


class TestFallback:
    def test_a_database_error_falls_back_to_the_per_process_counter(self, db, monkeypatch):
        import sqlite3

        def locked(*_a, **_k):
            raise sqlite3.OperationalError("database is locked")

        monkeypatch.setattr(TokenStore, "reserve_quota_window", locked)
        ctx = _ctx(db, limit=2)
        assert [_try(ctx), _try(ctx), _try(ctx)] == [True, True, False]
        assert _count(db) == 0

    def test_a_fallback_reservation_is_released_locally_not_in_the_shared_table(
        self, db, monkeypatch
    ):
        import sqlite3

        TokenStore(db).reserve_quota_window(ACCOUNT, QUOTA, int(NOW // 60), 5)
        monkeypatch.setattr(
            TokenStore,
            "reserve_quota_window",
            lambda *_a, **_k: (_ for _ in ()).throw(sqlite3.OperationalError("locked")),
        )
        ctx = _ctx(db, limit=5)

        def boom(**_kwargs):
            raise RuntimeError("backend write failed")

        monkeypatch.setattr(ctx.bus, "publish", boom)
        with pytest.raises(RuntimeError):
            _publish(ctx)
        assert _count(db) == 1  # another process's slot is untouched

    def test_a_store_without_the_shared_table_methods_uses_the_local_counter(self, db, monkeypatch):
        monkeypatch.delattr(TokenStore, "reserve_quota_window")
        ctx = _ctx(db, limit=1)
        assert _try(ctx)
        assert not _try(ctx)

    def test_no_token_store_means_no_limit(self):
        bus = Bus(backend=MemoryBackend())
        ctx = OperationContext(
            bus=bus, authz=ChannelAuthorizer(bus), token_store=None, allow_unauthenticated=False
        )
        for _ in range(5):
            message_ops.publish(
                ctx,
                Principal.user(USER, account_id=ACCOUNT),
                PublishRequest(channel="general", sender=USER, msg_type="chat", payload="x"),
            )
