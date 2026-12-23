"""Hot-path coverage: read-only peek/lookup APIs, set-based recovery, and the
bounded ``MailboxQueue.claim`` (ownership, fencing, readiness, liveness)."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest

from mansio_v1.mailbox import Mailbox, StaleFence
from mansio_v1.scheduler import MailboxQueue, Task


class Clock:
    def __init__(self, now: int = 1_000_000) -> None:
        self.now = now

    def __call__(self) -> int:
        return self.now


@pytest.fixture
def db(tmp_path: Path) -> str:
    return str(tmp_path / "mb.db")


def _body(requires: list[str] | None = None) -> str:
    return json.dumps({"title": "t", "payload": {}, "requires": requires or []})


# -- L1 read-only helpers ----------------------------------------------------


def test_peek_pending_fifo_pages_and_filters(db: str) -> None:
    with Mailbox(db) as mb:
        for i in range(5):
            mb.enqueue("r", f"b{i}", message_id=f"m{i}")
        mb.enqueue("other", "x", message_id="o0")
        claim = mb.claim("r", "w", lease_ms=1000)
        assert claim is not None and claim.message_id == "m0"
        first = mb.peek_pending("r", limit=2)
        assert [p.id for p in first] == ["m1", "m2"]
        assert [p.body for p in first] == ["b1", "b2"]
        rest = mb.peek_pending("r", limit=10, after_rowid=first[-1].rowid)
        assert [p.id for p in rest] == ["m3", "m4"]
        assert mb.peek_pending("none") == []
        with pytest.raises(ValueError):
            mb.peek_pending("r", limit=0)


def test_peek_and_lookups_do_not_take_the_write_lock(db: str) -> None:
    with Mailbox(db) as mb, Mailbox(db, busy_timeout_ms=200) as other:
        mb.enqueue("r", "b", message_id="m0")
        holder = sqlite3.connect(db, isolation_level=None)
        holder.execute("BEGIN IMMEDIATE")
        try:
            assert [p.id for p in other.peek_pending("r")] == ["m0"]
            assert other.acked_ids(["m0"]) == set()
            assert other.has_expired_claims(recipient="r") is False
        finally:
            holder.execute("ROLLBACK")
            holder.close()


def test_acked_ids_subset_and_chunking(db: str) -> None:
    with Mailbox(db) as mb:
        ids = [f"m{i}" for i in range(1200)]
        with mb._tx() as conn:
            conn.executemany(
                "INSERT INTO mailbox_messages (id, recipient, sender, body, status, revision, "
                "attempt, fence, created_at_ms, updated_at_ms) VALUES (?, 'r', '', '', ?, 1, 0, 0, 1, 1)",
                [(i, "acked" if n % 2 == 0 else "pending") for n, i in enumerate(ids)],
            )
        got = mb.acked_ids(ids + ["missing", "m0"])
        assert got == {i for n, i in enumerate(ids) if n % 2 == 0}
        assert mb.acked_ids([]) == set()


def test_has_expired_claims_follows_lease(db: str) -> None:
    clock = Clock()
    with Mailbox(db, clock=clock) as mb:
        mb.enqueue("r", "b", message_id="m0")
        assert not mb.has_expired_claims(recipient="r")
        mb.claim("r", "w", lease_ms=100)
        assert not mb.has_expired_claims(recipient="r")
        clock.now += 100
        assert mb.has_expired_claims(recipient="r")
        assert mb.has_expired_claims()
        assert not mb.has_expired_claims(recipient="elsewhere")


# -- set-based recovery / claim receipt -------------------------------------


def test_recovery_requeues_and_dead_letters_with_revision(db: str) -> None:
    clock = Clock()
    with Mailbox(db, clock=clock, max_attempts=2) as mb:
        for mid in ("a", "b"):
            mb.enqueue("r", mid, message_id=mid)
        mb.enqueue("q", "c", message_id="c")
        ca = mb.claim("r", "w", lease_ms=10)
        mb.claim("r", "w", lease_ms=10)  # b
        mb.claim("q", "w", lease_ms=10)  # c
        clock.now += 10
        rep = mb.recover_expired(recipient="r")
        assert (rep.requeued, rep.dead) == (2, 0)
        a = mb.get("a")
        assert a is not None and a.status == "pending" and a.claim_owner is None
        assert a.revision == ca.revision + 1 and a.lease_until_ms is None
        assert mb.get("c").status == "claimed"  # other recipient untouched
        # second attempt expires on the final attempt -> dead
        mb.claim("r", "w", lease_ms=10)
        mb.claim("r", "w", lease_ms=10)
        clock.now += 10
        rep = mb.recover_expired()
        assert (rep.requeued, rep.dead) == (1, 2)  # c requeued (attempt 1), a/b dead
        assert {m.id for m in mb.list_messages(status="dead")} == {"a", "b"}


def test_claim_receipt_matches_persisted_row(db: str) -> None:
    with Mailbox(db) as mb:
        mb.enqueue("r", "body", sender="s", message_id="m0")
        mb.enqueue("r", "body2", sender="s", message_id="m1")
        for claim in (
            mb.claim("r", "w1", lease_ms=5000),
            mb.claim_specific("m1", "r", "w2", lease_ms=5000),
        ):
            row = mb.get(claim.message_id)
            assert (row.recipient, row.sender, row.body) == (claim.recipient, claim.sender, claim.body)
            assert (row.claim_owner, row.fence, row.revision, row.attempt) == (
                claim.owner, claim.fence, claim.revision, claim.attempt,
            )
            assert (row.claimed_at_ms, row.lease_until_ms) == (claim.claimed_at_ms, claim.lease_until_ms)
            mb.ack(claim)  # receipt is valid for strict fencing


# -- MailboxQueue ------------------------------------------------------------


def _q(db: str, lease_ms: int = 5000) -> MailboxQueue:
    return MailboxQueue(Path(db), lease_ms=lease_ms)


def test_claim_does_not_touch_acked_history(db: str, monkeypatch: pytest.MonkeyPatch) -> None:
    q = _q(db)
    for i in range(30):
        q.add(Task(id=f"h{i}", project_id="old", title="h"))
        t = q.claim("a", "old")
        q.done("a", t.id, "ok", claim=t.claim)
    q.add(Task(id="x", project_id="p", title="x"))

    def boom(*a: object, **k: object) -> None:
        raise AssertionError("claim must not materialize message lists")

    monkeypatch.setattr(Mailbox, "list_messages", boom)
    t = q.claim("a", "p")
    assert t is not None and t.id == "x"


def test_dependency_readiness_and_blocked_head(db: str) -> None:
    q = _q(db)
    q.add(Task(id="blocked", project_id="p", title="b", requires=["dep"]))
    q.add(Task(id="free", project_id="p", title="f"))
    q.add(Task(id="dep", project_id="p", title="d"))
    first = q.claim("a", "p")
    assert first.id == "free"  # oldest *ready* task; blocked head skipped
    second = q.claim("a", "p")
    assert second.id == "dep"
    assert q.claim("a", "p") is None  # blocked still blocked while dep is only claimed
    q.done("a", "free", "ok", claim=first.claim)
    assert q.claim("a", "p") is None
    q.done("a", "dep", "ok", claim=second.claim)
    third = q.claim("a", "p")
    assert third.id == "blocked" and third.requires == ["dep"]


def test_ready_task_beyond_many_blocked_heads_is_not_starved(db: str) -> None:
    q = _q(db)
    n = MailboxQueue._PAGE * 2 + 5
    for i in range(n):
        q.add(Task(id=f"b{i}", project_id="p", title="b", requires=["never"]))
    q.add(Task(id="ready", project_id="p", title="r"))
    assert q.claim("a", "p").id == "ready"


def test_dependency_in_other_project_and_dead_dep(db: str) -> None:
    q = _q(db)
    q.add(Task(id="d", project_id="other", title="d"))
    q.add(Task(id="t", project_id="p", title="t", requires=["d"]))
    assert q.claim("a", "p") is None
    d = q.claim("a", "other")
    q.done("a", "d", "ok", claim=d.claim)
    assert q.claim("a", "p").id == "t"


def test_idle_poll_does_not_block_on_writer(db: str) -> None:
    q = _q(db)
    q.add(Task(id="x", project_id="busy", title="x"))
    q.claim("a", "empty")  # open the connection
    holder = sqlite3.connect(db, isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")
    try:
        start = time.monotonic()
        assert q.claim("a", "empty") is None
        assert time.monotonic() - start < 0.5
    finally:
        holder.execute("ROLLBACK")
        holder.close()


def test_concurrent_claims_exactly_once(db: str) -> None:
    q = _q(db)
    n = 40
    for i in range(n):
        q.add(Task(id=f"t{i}", project_id="p", title="t"))
    got: list[str] = []
    lock = threading.Lock()

    def worker(name: str) -> None:
        while True:
            t = q.claim(name, "p")
            if t is None:
                return
            q.done(name, t.id, "ok", claim=t.claim)
            with lock:
                got.append(t.id)

    threads = [threading.Thread(target=worker, args=(f"w{i}",)) for i in range(6)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(30)
    assert sorted(got) == sorted(f"t{i}" for i in range(n))


def test_lost_race_falls_through_to_next_ready_candidate(
    db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    q = _q(db)
    q.add(Task(id="a", project_id="p", title="a"))
    q.add(Task(id="b", project_id="p", title="b"))
    real = Mailbox.claim_first_of
    calls: list[tuple[str, ...]] = []

    def raced(self: Mailbox, ids: object, *args: object, **kw: object):
        calls.append(tuple(ids))  # type: ignore[arg-type]
        # another agent takes "a" between the read-only peek and our claim
        with Mailbox(db) as other:
            assert other.claim_specific("a", "p", "rival", lease_ms=60_000)
        return real(self, ids, *args, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(Mailbox, "claim_first_of", raced)
    assert q.claim("w", "p").id == "b"
    assert calls == [("a", "b")]  # one claim transaction for both candidates


def test_claim_first_of_picks_oldest_pending_among_ids(db: str) -> None:
    with Mailbox(db) as mb:
        for i in range(4):
            mb.enqueue("r", f"b{i}", message_id=f"m{i}")
        mb.enqueue("other", "x", message_id="o0")
        taken = mb.claim_specific("m1", "r", "w0", lease_ms=60_000)
        assert taken is not None
        c = mb.claim_first_of(["o0", "m3", "m1", "m2"], "r", "w1", lease_ms=60_000)
        # o0 is another recipient, m1 is claimed: oldest remaining is m2
        assert c is not None and c.message_id == "m2" and c.fence == 1 and c.attempt == 1
        assert mb.claim_first_of(["m1", "o0", "nope"], "r", "w1", lease_ms=1000) is None
        with pytest.raises(ValueError):
            mb.claim_first_of([], "r", "w1", lease_ms=1000)
        with pytest.raises(StaleFence):
            mb.ack(replace(taken, fence=99))


def test_claim_first_of_recovers_expired_only_when_needed(
    db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    import mansio_v1.mailbox as mailbox_mod

    clock = Clock()
    recoveries: list[int] = []
    real = mailbox_mod._recover_in_tx

    def counting(*a: object, **kw: object):
        recoveries.append(1)
        return real(*a, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(mailbox_mod, "_recover_in_tx", counting)
    with Mailbox(db, clock=clock) as mb:
        mb.enqueue("r", "b", message_id="m0")
        mb.enqueue("r", "b", message_id="m1")
        first = mb.claim_specific("m0", "r", "w0", lease_ms=1000)
        assert first is not None
        recoveries.clear()
        # live lease: the recovery UPDATEs must not run at all
        c = mb.claim_first_of(["m0", "m1"], "r", "w1", lease_ms=1000)
        assert c is not None and c.message_id == "m1"
        assert recoveries == []
        clock.now += 1000  # both leases expire
        again = mb.claim_first_of(["m0", "m1"], "r", "w2", lease_ms=1000)
        assert again is not None and again.message_id == "m0" and again.attempt == 2
        assert recoveries == [1]  # ran exactly once, because a lease expired
        with pytest.raises(StaleFence):
            mb.ack(first)


def test_expired_claim_is_recovered_fenced_and_redelivered(db: str) -> None:
    q = _q(db, lease_ms=1000)
    q.add(Task(id="t", project_id="p", title="t"))
    first = q.claim("a1", "p")
    assert q.claim("a2", "p") is None  # live lease: not claimable
    time.sleep(1.1)
    second = q.claim("a2", "p")
    assert second.id == "t" and second.fence == first.fence + 1
    with pytest.raises(PermissionError):
        q.done("a1", "t", "late", claim=first.claim)  # fenced out
    q.done("a2", "t", "ok", claim=second.claim)
    with pytest.raises(PermissionError):
        q.done("a2", "t", "again", claim=first.claim)  # wrong receipt


def test_expired_final_attempt_goes_dead_and_is_not_redelivered(db: str) -> None:
    q = _q(db, lease_ms=1000)
    q.add(Task(id="t", project_id="p", title="t"))
    for owner in ("a1", "a2", "a3"):  # max_attempts=3
        assert q.claim(owner, "p").id == "t"
        time.sleep(1.05)
    assert q.claim("a4", "p") is None
    with Mailbox(db) as mb:
        assert mb.get("t").status == "dead"


def test_claim_scan_is_bounded_by_one_chunk_past_the_first_ready_row(
    db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    q = _q(db)
    q.add(Task(id="ready", project_id="p", title="r"))
    for i in range(600):  # deep blocked tail behind the single ready row
        q.add(Task(id=f"blk{i}", project_id="p", title="b", requires=["never"]))
    peeks: list[int] = []
    lookups: list[int] = []
    real_peek, real_acked = Mailbox.peek_pending, Mailbox.acked_ids

    def peek(self: Mailbox, *a: object, **kw: object):
        peeks.append(1)
        return real_peek(self, *a, **kw)

    def acked(self: Mailbox, ids: object):
        lookups.append(1)
        return real_acked(self, ids)  # type: ignore[arg-type]

    monkeypatch.setattr(Mailbox, "peek_pending", peek)
    monkeypatch.setattr(Mailbox, "acked_ids", acked)
    task = q.claim("w", "p")
    assert task is not None and task.id == "ready"
    assert len(peeks) == 1  # one page, not the 600-row tail
    assert len(lookups) == 1  # one chunk's dependency lookup


def test_lost_race_in_first_chunk_continues_to_a_later_chunk(
    db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    q = _q(db)
    q.add(Task(id="a", project_id="p", title="a"))
    for i in range(7):  # fills the rest of chunk 1 with blocked rows
        q.add(Task(id=f"blk{i}", project_id="p", title="b", requires=["never"]))
    q.add(Task(id="b", project_id="p", title="b"))  # ready, in chunk 2
    real = Mailbox.claim_first_of
    rivals: list[int] = []

    def raced(self: Mailbox, ids: object, *args: object, **kw: object):
        if not rivals:
            rivals.append(1)
            with Mailbox(db) as other:
                assert other.claim_specific("a", "p", "rival", lease_ms=60_000)
        return real(self, ids, *args, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(Mailbox, "claim_first_of", raced)
    task = q.claim("w", "p")
    assert task is not None and task.id == "b"


def test_claim_requires_all_dependencies_acked(db: str) -> None:
    q = _q(db)
    q.add(Task(id="d1", project_id="p", title="d1"))
    q.add(Task(id="d2", project_id="p", title="d2"))
    q.add(Task(id="t", project_id="p", title="t", requires=["d1", "d2"]))
    first = q.claim("w", "p")
    second = q.claim("w", "p")
    assert first is not None and second is not None
    assert {first.id, second.id} == {"d1", "d2"}
    q.done("w", first.id, "ok", claim=first.claim)
    assert q.claim("w", "p") is None  # only one of two dependencies is acked
    q.done("w", second.id, "ok", claim=second.claim)
    ready = q.claim("w", "p")
    assert ready is not None and ready.id == "t"


def test_claim_first_of_sets_lease_from_claim_time(db: str) -> None:
    clock = Clock()
    with Mailbox(db, clock=clock) as mb:
        mb.enqueue("r", "b", message_id="m0")
        claim = mb.claim_first_of(["m0"], "r", "w", lease_ms=7_000)
        assert claim is not None
        assert claim.lease_until_ms == claim.claimed_at_ms + 7_000 == clock.now + 7_000
        row = mb.get("m0")
        assert row.lease_until_ms == claim.lease_until_ms
        assert row.revision == claim.revision and row.fence == claim.fence


def test_claim_first_of_rolls_back_when_the_transaction_fails(
    db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = Mailbox._claim_row_in_tx

    def boom(conn: sqlite3.Connection, *args: object, **kw: object):
        real(conn, *args, **kw)  # type: ignore[arg-type]
        raise RuntimeError("fail after the UPDATE")

    with Mailbox(db) as mb:
        mb.enqueue("r", "b", message_id="m0")
        monkeypatch.setattr(Mailbox, "_claim_row_in_tx", staticmethod(boom))
        with pytest.raises(RuntimeError):
            mb.claim_first_of(["m0"], "r", "w", lease_ms=1_000)
        monkeypatch.undo()
        row = mb.get("m0")
        assert (row.status, row.fence, row.attempt, row.revision) == ("pending", 0, 0, 1)
        assert mb.claim_first_of(["m0"], "r", "w", lease_ms=1_000) is not None


@pytest.mark.parametrize(("lost_chunks", "expect"), [(7, "r7"), (8, None)])
def test_claim_gives_up_after_exactly_max_groups_lost_chunks(
    db: str, monkeypatch: pytest.MonkeyPatch, lost_chunks: int, expect: str | None
) -> None:
    q = _q(db)
    assert q._MAX_GROUPS == 8  # pins the lost-race budget (same as the pre-batch 8)
    for k in range(9):  # one ready row at the head of each chunk of 8
        q.add(Task(id=f"r{k}", project_id="p", title="r"))
        for i in range(7):
            q.add(Task(id=f"b{k}-{i}", project_id="p", title="b", requires=["never"]))
    real = Mailbox.claim_first_of
    rivals: list[int] = []

    def raced(self: Mailbox, ids: object, *args: object, **kw: object):
        if len(rivals) < lost_chunks:
            victim = f"r{len(rivals)}"
            rivals.append(1)
            with Mailbox(db) as other:  # a rival takes this group's only ready row
                assert other.claim_specific(victim, "p", "rival", lease_ms=60_000)
        return real(self, ids, *args, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(Mailbox, "claim_first_of", raced)
    task = q.claim("w", "p")
    assert (task.id if task else None) == expect
