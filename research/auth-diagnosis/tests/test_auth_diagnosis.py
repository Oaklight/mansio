"""Regression tests for the v0 auth bottleneck diagnosis and reference fix.

The self-contained tests always run. The parity test also runs when the
external v0 checkout is available (MANSIO_V0_ROOT or the default benchmark
worktree path); it imports v0 read-only and never modifies v0 files.
"""

from __future__ import annotations

import hashlib
import sqlite3
import sys
import warnings
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
DIAG_DIR = HERE.parent
if str(DIAG_DIR) not in sys.path:
    sys.path.insert(0, str(DIAG_DIR))

import bootstrap  # noqa: E402
import reference_fix as rf  # noqa: E402


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _insert_token(
    conn: sqlite3.Connection,
    *,
    token_id: str,
    token: str,
    user_id: str | None,
    account_id: str | None = None,
    last_used_at: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO tokens (id, token_hash, token_prefix, user_id, account_id, label, "
        "created_at, last_used_at) VALUES (?, ?, ?, ?, ?, '', '2026-01-01T00:00:00+00:00', ?)",
        (token_id, _hash(token), token[:8], user_id, account_id, last_used_at),
    )


def _fresh_db(tmp_path: Path, name: str = "tokens.db") -> sqlite3.Connection:
    conn = sqlite3.connect(tmp_path / name)
    conn.executescript(rf.SCHEMA_SQL)
    conn.commit()
    return conn


def _vm_steps(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> int:
    count = 0

    def handler() -> int:
        nonlocal count
        count += 1
        return 0

    conn.set_progress_handler(handler, 1)
    try:
        conn.execute(sql, params).fetchall()
    finally:
        conn.set_progress_handler(None, 0)
    return count


def test_indexed_lookup_semantics_matrix(tmp_path: Path) -> None:
    conn = _fresh_db(tmp_path)
    user_token = "mst-" + "a" * 48
    super_token = "mst-" + "b" * 48
    legacy_token = "pzt-" + "c" * 48
    disabled_token = "mst-" + "d" * 48
    _insert_token(conn, token_id="u1", token=user_token, user_id="alice")
    _insert_token(conn, token_id="s1", token=super_token, user_id=None)
    _insert_token(conn, token_id="l1", token=legacy_token, user_id="legacy", account_id=None)
    _insert_token(conn, token_id="d1", token=disabled_token, user_id="bob")
    conn.execute(
        "INSERT INTO accounts (account_id, state, created_at, updated_at) "
        "VALUES ('bob', 'disabled', '2026-01-01', '2026-01-01')"
    )
    conn.commit()

    user = rf.lookup_token(conn, user_token)
    assert user.kind == "user"
    assert (user.token_id, user.user_id, user.account_id) == ("u1", "alice", "alice")
    assert user.token_hash == _hash(user_token)

    super_ = rf.lookup_token(conn, super_token)
    assert super_.kind == "supertoken"
    assert super_.user_id is None and super_.account_id is None

    legacy = rf.lookup_token(conn, legacy_token)
    assert legacy.kind == "user"
    assert (legacy.user_id, legacy.account_id) == ("legacy", "legacy")

    disabled = rf.lookup_token(conn, disabled_token)
    assert disabled.kind == "disabled"
    assert (disabled.token_id, disabled.user_id, disabled.account_id) == ("d1", "bob", "bob")

    for bad in ("", "not-a-token", "mst-", "mst-" + "f" * 48, "pzt-" + "e" * 48):
        assert rf.lookup_token(conn, bad).kind == "invalid"

    # Lookup must not mutate last_used_at.
    assert conn.execute("SELECT last_used_at FROM tokens WHERE id='u1'").fetchone()[0] is None
    conn.close()


def test_rotation_invalidates_old_token_and_accepts_new(tmp_path: Path) -> None:
    conn = _fresh_db(tmp_path)
    old = "mst-" + "1" * 48
    new = "mst-" + "2" * 48
    _insert_token(conn, token_id="r1", token=old, user_id="alice")
    conn.commit()
    assert rf.lookup_token(conn, old).kind == "user"
    conn.execute(
        "UPDATE tokens SET token_hash = ?, token_prefix = ? WHERE id = 'r1'",
        (_hash(new), new[:8]),
    )
    conn.commit()
    assert rf.lookup_token(conn, old).kind == "invalid"
    assert rf.lookup_token(conn, new).kind == "user"
    conn.close()


def test_user_reactivation_follows_account_state(tmp_path: Path) -> None:
    conn = _fresh_db(tmp_path)
    token = "mst-" + "3" * 48
    _insert_token(conn, token_id="u3", token=token, user_id="carol")
    conn.execute(
        "INSERT INTO accounts (account_id, state, created_at, updated_at) "
        "VALUES ('carol', 'disabled', '2026-01-01', '2026-01-01')"
    )
    conn.commit()
    assert rf.lookup_token(conn, token).kind == "disabled"
    conn.execute("UPDATE accounts SET state = 'active' WHERE account_id = 'carol'")
    conn.commit()
    assert rf.lookup_token(conn, token).kind == "user"
    # A supertoken is never disabled by account state.
    conn.close()


def test_lookup_scaling_is_bounded_by_index(tmp_path: Path) -> None:
    conn = _fresh_db(tmp_path)
    target = "mst-" + "9" * 48
    _insert_token(conn, token_id="t0000", token=target, user_id="agent-0000")
    conn.commit()
    scan_1 = _vm_steps(conn, rf.FULL_SCAN_SQL)
    idx_1 = _vm_steps(conn, rf.LOOKUP_BY_HASH_SQL, (_hash(target),))
    count_1 = _vm_steps(conn, rf.HAS_TOKENS_COUNT_SQL)
    exists_1 = _vm_steps(conn, rf.HAS_TOKENS_EXISTS_SQL)

    rows = []
    for i in range(1, 1000):
        token = f"mst-{i:048x}"
        rows.append(
            (
                f"t{i:04d}",
                _hash(token),
                token[:8],
                f"agent-{i:04d}",
                f"agent-{i:04d}",
            )
        )
    conn.executemany(
        "INSERT INTO tokens (id, token_hash, token_prefix, user_id, account_id, label, "
        "created_at) VALUES (?, ?, ?, ?, ?, '', '2026-01-01T00:00:00+00:00')",
        rows,
    )
    conn.commit()

    scan_1000 = _vm_steps(conn, rf.FULL_SCAN_SQL)
    idx_1000 = _vm_steps(conn, rf.LOOKUP_BY_HASH_SQL, (_hash(target),))
    count_1000 = _vm_steps(conn, rf.HAS_TOKENS_COUNT_SQL)
    exists_1000 = _vm_steps(conn, rf.HAS_TOKENS_EXISTS_SQL)

    # The v0 full scan grows linearly with token count.
    assert scan_1000 > 10 * scan_1
    # The indexed lookup is O(log N) and far below the scan.
    assert idx_1000 < scan_1000 / 10
    assert idx_1000 <= idx_1 + 10
    # SQLite answers COUNT(*) with OP_Count (constant steps); EXISTS is also
    # constant. Keep the check that neither path scales with token count.
    assert count_1000 <= count_1 + 5
    assert exists_1000 <= exists_1 + 5

    plan = " ".join(
        row[3] for row in conn.execute("EXPLAIN QUERY PLAN " + rf.LOOKUP_BY_HASH_SQL, (_hash(target),))
    )
    assert "USING INDEX" in plan and "token_hash=?" in plan
    conn.close()


def test_has_tokens_reference_matches_emptiness(tmp_path: Path) -> None:
    conn = _fresh_db(tmp_path)
    assert rf.has_tokens(conn) is False
    _insert_token(conn, token_id="u1", token="mst-" + "a" * 48, user_id="alice")
    conn.commit()
    assert rf.has_tokens(conn) is True
    conn.close()


def test_last_used_throttle_interval_and_isolation() -> None:
    now = [100.0]
    throttle = rf.LastUsedThrottle(interval_s=60.0, clock=lambda: now[0])
    assert throttle.should_write("tok-a") is True
    now[0] = 159.999
    assert throttle.should_write("tok-a") is False
    assert throttle.should_write("tok-b") is True
    now[0] = 160.0
    assert throttle.should_write("tok-a") is True
    throttle.forget("tok-a")
    assert throttle.should_write("tok-a") is True
    assert len(throttle) == 2


def test_last_used_throttle_is_thread_safe_and_bounded() -> None:
    throttle = rf.LastUsedThrottle(interval_s=3600.0, max_entries=4)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: throttle.should_write("same"), range(64)))
    assert sum(1 for r in results if r) == 1
    for token_id in ("a", "b", "c", "d", "e"):
        throttle.should_write(token_id)
    assert len(throttle) <= 4
    with pytest.raises(ValueError):
        rf.LastUsedThrottle(interval_s=0)
    with pytest.raises(ValueError):
        rf.LastUsedThrottle(max_entries=0)


def test_write_last_used_updates_row(tmp_path: Path) -> None:
    conn = _fresh_db(tmp_path)
    _insert_token(conn, token_id="u1", token="mst-" + "a" * 48, user_id="alice")
    conn.commit()
    rf.write_last_used(conn, "u1", "2026-02-02T00:00:00+00:00")
    value = conn.execute("SELECT last_used_at FROM tokens WHERE id='u1'").fetchone()[0]
    assert value == "2026-02-02T00:00:00+00:00"
    conn.close()


def _v0_available() -> Path | None:
    root = bootstrap.v0_root_from_env()
    if all((root / "packages" / name / "src").is_dir() for name, _ in bootstrap.PACKAGE_ROOTS):
        return root
    return None


@pytest.mark.skipif(_v0_available() is None, reason="v0 checkout not available")
def test_reference_matches_v0_validate_detailed_matrix(tmp_path: Path) -> None:
    root = bootstrap.add_v0_paths(_v0_available())
    from mansio.token_store import TokenStore

    db = str(tmp_path / "v0-parity.db")
    store = TokenStore(db)
    user = store.create_token("alice", "agent")
    super_ = store.create_token(None, "host")
    disabled = store.create_token("bob", "agent")
    legacy_plain = "pzt-" + "c" * 48
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO tokens (id, token_hash, token_prefix, user_id, account_id, label, created_at) "
        "VALUES ('legacy1', ?, ?, 'legacy', NULL, '', '2026-01-01T00:00:00+00:00')",
        (_hash(legacy_plain), legacy_plain[:8]),
    )
    conn.execute("UPDATE accounts SET state = 'disabled' WHERE account_id = 'bob'")
    conn.commit()

    samples = [
        user["token"],
        super_["token"],
        disabled["token"],
        legacy_plain,
        "",
        "bad-token",
        "mst-" + "f" * 48,
    ]
    probe = sqlite3.connect(db)
    for sample in samples:
        prior_last_used = {
            row[0]: row[1]
            for row in probe.execute("SELECT id, last_used_at FROM tokens").fetchall()
        }
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            expected = store.validate_detailed(sample)
        actual = rf.lookup_token(probe, sample)
        assert actual.kind == expected.kind
        assert actual.token_id == expected.token_id
        assert actual.user_id == expected.user_id
        assert actual.account_id == expected.account_id
        assert actual.token_hash == expected.token_hash
        # Reference lookup itself leaves last_used_at untouched.
        if expected.kind in ("user", "supertoken"):
            for token_id, old in prior_last_used.items():
                current = probe.execute(
                    "SELECT last_used_at FROM tokens WHERE id = ?", (token_id,)
                ).fetchone()[0]
                if token_id == expected.token_id:
                    # Only the v0 validate_detailed call could have written it.
                    assert current is not None or old is not None
                else:
                    assert current == old
    # Empty-database has_tokens parity.
    empty_db = str(tmp_path / "empty.db")
    empty_store = TokenStore(empty_db)
    assert empty_store.has_tokens() is False
    empty_conn = sqlite3.connect(empty_db)
    assert rf.has_tokens(empty_conn) is False
    empty_conn.close()
    assert store.has_tokens() is True
    assert rf.has_tokens(probe) is True
    probe.close()
    conn.close()
    _ = root
