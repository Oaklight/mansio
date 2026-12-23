"""Group commit: durability before ack, per-op isolation, fencing, crash rollback."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

from mansio_v1.groupcommit import GroupCommitConfig, GroupCommitter
from mansio_v1.mailbox import IdConflict, Mailbox, OutgoingMessage, StaleFence
from mansio_v1.scheduler import MailboxQueue, Task


class Clock:
    def __init__(self, now: int = 1_000_000) -> None:
        self.now = now

    def __call__(self) -> int:
        return self.now


@pytest.fixture
def db(tmp_path: Path) -> str:
    return str(tmp_path / "mb.db")


def _together(gc: GroupCommitter, calls):
    """Run calls concurrently; return each result or exception, in order."""
    out: list[object] = [None] * len(calls)
    barrier = threading.Barrier(len(calls))

    def run(i: int) -> None:
        barrier.wait()
        try:
            out[i] = calls[i]()
        except Exception as exc:  # noqa: BLE001
            out[i] = exc

    ts = [threading.Thread(target=run, args=(i,)) for i in range(len(calls))]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    return out


def _one_batch(n: int) -> GroupCommitConfig:
    # Long window + max_batch == n: the batch closes only when all n arrived.
    return GroupCommitConfig(window_ms=5_000, max_batch=n)


def _claims(mb: Mailbox, n: int, lease_ms: int = 10_000):
    for i in range(n):
        mb.enqueue("r", f"b{i}", message_id=f"m{i}")
    return [mb.claim("r", f"w{i}", lease_ms=lease_ms) for i in range(n)]


def test_batch_shares_one_commit_and_results_are_durable(db: str) -> None:
    with Mailbox(db) as mb:
        claims = _claims(mb, 8)
    gate = threading.Event()
    results: dict[int, object] = {}
    # Long window + max_batch == 8: the batch closes only when all 8 arrived.
    with GroupCommitter(db, config=_one_batch(8)) as gc:
        def run(i: int) -> None:
            gate.wait()
            results[i] = gc.ack(claims[i], result=f"r{i}")

        ts = [threading.Thread(target=run, args=(i,)) for i in range(8)]
        for t in ts:
            t.start()
        gate.set()
        for t in ts:
            t.join()
        assert gc.stats.ops == 8
        assert gc.stats.batches == 1  # one commit for eight ops
        assert gc.stats.max_batch_seen == 8
    with Mailbox(db) as mb:
        for i in range(8):
            m = mb.get(f"m{i}")
            assert m is not None and m.status == "acked" and m.result == f"r{i}"


def test_stale_fence_fails_only_that_op(db: str) -> None:
    clock = Clock()
    with Mailbox(db, clock=clock) as mb:
        good, stale, expired = _claims(mb, 3, lease_ms=1000)
        mb.release(stale)  # fence advances: `stale` receipt is now fenced
    with GroupCommitter(db, clock=clock, config=_one_batch(3)) as gc:
        out = _together(
            gc,
            [
                lambda: gc.ack(good, result="ok"),
                lambda: gc.ack(stale, result="no"),
                lambda: gc.renew(expired, lease_ms=5000),
            ],
        )
        assert gc.stats.batches == 1 and gc.stats.failed_ops == 1
        assert out[0].status == "acked"  # type: ignore[union-attr]
        assert isinstance(out[1], StaleFence)
        assert out[2].lease_until_ms == clock.now + 5000  # type: ignore[union-attr]
    with Mailbox(db, clock=clock) as mb:
        assert mb.get("m0").status == "acked"  # type: ignore[union-attr]
        assert mb.get("m1").status == "pending"  # type: ignore[union-attr]
        assert mb.get("m2").lease_until_ms == clock.now + 5000  # type: ignore[union-attr]


def test_lease_expiry_is_evaluated_at_execution_time(db: str) -> None:
    clock = Clock()
    with Mailbox(db, clock=clock) as mb:
        (c,) = _claims(mb, 1, lease_ms=1000)
    clock.now += 1000
    with GroupCommitter(db, clock=clock) as gc:
        with pytest.raises(StaleFence):
            gc.ack(c)
        with pytest.raises(StaleFence):
            gc.renew(c, lease_ms=1000)


def test_ack_successors_atomic_and_conflict_isolated(db: str) -> None:
    with Mailbox(db) as mb:
        a, b = _claims(mb, 2)
        mb.enqueue("next", "taken", message_id="succ-b")
    with GroupCommitter(db, config=_one_batch(2)) as gc:
        out = _together(
            gc,
            [
                lambda: gc.ack(
                    a, next_messages=[OutgoingMessage("next", "x", "succ-a", "s")]
                ),
                # conflicting body for an existing id: the whole op rolls back
                lambda: gc.ack(
                    b, next_messages=[OutgoingMessage("next", "DIFF", "succ-b")]
                ),
            ],
        )
        assert gc.stats.batches == 1
        assert out[0].status == "acked"  # type: ignore[union-attr]
        assert isinstance(out[1], IdConflict)
    with Mailbox(db) as mb:
        assert mb.get("m0").status == "acked"  # type: ignore[union-attr]
        assert mb.get("succ-a") is not None
        assert mb.get("m1").status == "claimed"  # type: ignore[union-attr]


def test_on_commit_runs_after_commit_only_for_successes(db: str) -> None:
    clock = Clock()
    with Mailbox(db, clock=clock) as mb:
        good, bad = _claims(mb, 2)
        mb.release(bad)
    seen: list[tuple[str, str]] = []

    def notify(msg: object) -> None:
        # The row must already be durable and visible from another connection.
        with Mailbox(db, clock=clock) as other:
            row = other.get(good.message_id)
            assert row is not None
            seen.append((row.status, "ok"))
        raise RuntimeError("callback errors must not affect the result")

    with GroupCommitter(db, clock=clock) as gc:
        msg = gc.ack(good, on_commit=notify)
        assert msg.status == "acked"
        with pytest.raises(StaleFence):
            gc.ack(bad, on_commit=lambda m: seen.append(("bad", "called")))
    assert seen == [("acked", "ok")]


def test_commit_failure_rolls_back_everything_and_notifies_nobody(db: str) -> None:
    with Mailbox(db) as mb:
        claims = _claims(mb, 3)
    called: list[int] = []

    def boom() -> None:
        raise RuntimeError("injected pre-commit failure")

    gc = GroupCommitter(db, before_commit=boom)
    try:
        for c in claims:
            with pytest.raises(RuntimeError):
                gc.ack(c, on_commit=lambda m: called.append(1))
    finally:
        gc.close()
    assert called == []
    with Mailbox(db) as mb:
        assert all(mb.get(c.message_id).status == "claimed" for c in claims)  # type: ignore[union-attr]


def test_crash_before_commit_leaves_claims_recoverable(db: str, tmp_path: Path) -> None:
    clock = Clock()
    with Mailbox(db, clock=clock) as mb:
        claims = _claims(mb, 4, lease_ms=1000)
    script = tmp_path / "crash.py"
    script.write_text(
        textwrap.dedent(
            f"""
            import os, sys
            from mansio_v1.groupcommit import GroupCommitter
            from mansio_v1.mailbox import Mailbox
            db = {db!r}
            with Mailbox(db) as mb:
                cs = [mb.get(f"m{{i}}") for i in range(4)]
            gc = GroupCommitter(db, before_commit=lambda: os._exit(17))
            # Reconstruct receipts by re-reading rows (same owner/fence/revision).
            from mansio_v1.mailbox import Claim
            for m in cs:
                c = Claim(message_id=m.id, recipient=m.recipient, sender=m.sender,
                          body=m.body, owner=m.claim_owner, fence=m.fence,
                          revision=m.revision, attempt=m.attempt,
                          claimed_at_ms=m.claimed_at_ms, lease_until_ms=m.lease_until_ms)
                gc.ack(c)
            """
        )
    )
    import os
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
    proc = subprocess.run([sys.executable, str(script)], check=False, capture_output=True, text=True, env=env)
    assert proc.returncode == 17, proc.stderr
    with Mailbox(db, clock=clock) as mb:
        for c in claims:
            row = mb.get(c.message_id)
            assert row is not None and row.status == "claimed" and row.result is None
        clock.now += 1000
        report = mb.recover_expired()
        assert report.requeued == 4
        again = mb.claim("r", "w-new", lease_ms=1000)
        assert again is not None and again.attempt == 2
        # the pre-crash receipt stays fenced out
        with pytest.raises(StaleFence):
            mb.ack(claims[0])


def test_closed_committer_rejects_new_ops(db: str) -> None:
    from mansio_v1.mailbox import MailboxError

    with Mailbox(db) as mb:
        (c,) = _claims(mb, 1)
    gc = GroupCommitter(db)
    gc.close()
    with pytest.raises(MailboxError):
        gc.ack(c)


def test_config_validation() -> None:
    with pytest.raises(ValueError):
        GroupCommitConfig(window_ms=-1)
    with pytest.raises(ValueError):
        GroupCommitConfig(max_batch=0)


def test_mailbox_queue_group_commit_matches_plain_semantics(tmp_path: Path) -> None:
    q = MailboxQueue(
        tmp_path / "q.db", lease_ms=60_000, group_commit=GroupCommitConfig()
    )
    try:
        q.add(Task(id="a", project_id="p", title="a"))
        q.add(Task(id="b", project_id="p", title="b", requires=["a"]))
        a = q.claim("w1", "p")
        assert a is not None and a.id == "a" and a.claim is not None
        assert q.claim("w2", "p") is None  # b is dependency-blocked
        renewed = q.renew("w1", "a", claim=a.claim)
        assert renewed.revision == a.claim.revision + 1
        with pytest.raises(PermissionError):  # old receipt: revision moved on
            q.done("w1", "a", "x", claim=a.claim)
        with pytest.raises(PermissionError):  # wrong owner
            q.done("w2", "a", "x", claim=renewed)
        q.done("w1", "a", "ok", claim=renewed)
        b = q.claim("w2", "p")
        assert b is not None and b.id == "b"
    finally:
        q.close()


# -- committer failure modes: bounded failure, explicit close, fork -----------


class _Die(BaseException):
    """Escapes ``except Exception`` like a real interpreter-level failure."""


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_dead_committer_fails_the_batch_and_every_later_call(db: str) -> None:
    from mansio_v1.mailbox import MailboxError

    with Mailbox(db) as mb:
        a, b = _claims(mb, 2)

    def die() -> None:
        raise _Die

    gc = GroupCommitter(db, before_commit=die)
    start = time.monotonic()
    with pytest.raises(MailboxError):
        gc.ack(a)
    with pytest.raises(MailboxError):
        gc.ack(b)  # the thread is gone: fail at once, no hang
    assert time.monotonic() - start < 5
    gc.close()
    with Mailbox(db) as mb:
        assert mb.get("m0").status == "claimed"  # type: ignore[union-attr]


def test_stuck_committer_times_out_and_unstarted_ops_are_never_applied(db: str) -> None:
    from mansio_v1.mailbox import MailboxError

    with Mailbox(db) as mb:
        first, second = _claims(mb, 2)
    release = threading.Event()
    entered = threading.Event()

    def stall() -> None:
        entered.set()
        release.wait(30)

    gc = GroupCommitter(
        db, busy_timeout_ms=200, submit_margin_s=0.2, before_commit=stall
    )
    out: dict[str, object] = {}

    def run_first() -> None:
        try:
            gc.ack(first)
        except Exception as exc:  # noqa: BLE001
            out["first"] = exc

    t = threading.Thread(target=run_first)
    t.start()
    assert entered.wait(5)
    start = time.monotonic()
    with pytest.raises(MailboxError, match="not applied"):
        gc.ack(second)  # queued behind the stuck batch
    assert time.monotonic() - start < 3  # bounded by busy_timeout + margin
    t.join(5)
    assert isinstance(out["first"], MailboxError)
    assert "outcome unknown" in str(out["first"])
    release.set()
    gc.close()
    with Mailbox(db) as mb:
        assert mb.get("m1").status == "claimed"  # cancelled op was skipped
        assert mb.get("m1").result is None  # type: ignore[union-attr]


def test_close_commits_queued_ops_then_rejects(db: str) -> None:
    from mansio_v1.mailbox import MailboxError

    with Mailbox(db) as mb:
        claims = _claims(mb, 4)
    gc = GroupCommitter(db, config=GroupCommitConfig(window_ms=300, max_batch=64))
    results: list[object] = [None] * 4

    def run(i: int) -> None:
        try:
            results[i] = gc.ack(claims[i])
        except Exception as exc:  # noqa: BLE001
            results[i] = exc

    ts = [threading.Thread(target=run, args=(i,)) for i in range(4)]
    for t in ts:
        t.start()
    time.sleep(0.1)  # all four are queued inside the window
    gc.close()
    for t in ts:
        t.join(5)
    assert all(getattr(r, "status", None) == "acked" for r in results)
    with pytest.raises(MailboxError):
        gc.ack(claims[0])


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")
def test_forked_child_fails_fast_and_queue_rebuilds_its_committer(tmp_path: Path) -> None:
    from mansio_v1.mailbox import MailboxError

    q = MailboxQueue(tmp_path / "q.db", lease_ms=60_000, group_commit=GroupCommitConfig())
    q.add(Task(id="a", project_id="p", title="a"))
    q.add(Task(id="b", project_id="p", title="b"))
    inherited = q._gc_ref
    assert inherited is not None
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:  # child
        code = 1
        try:
            try:
                inherited.claim_specific("a", "p", "child", lease_ms=1000)
            except MailboxError:
                code = 2  # inherited committer fails fast
            task = q.claim("child", "p")  # queue builds a fresh committer
            if task is not None and q._gc_ref is not inherited:
                code = 0 if code == 2 else 3
            q.close()
        finally:
            os.write(w, bytes([code]))
            os._exit(0)
    os.close(w)
    status = os.read(r, 1)
    os.waitpid(pid, 0)
    assert status == b"\x00"
    q.close()


def test_close_of_stuck_committer_fails_queued_ops_and_thread_exits_when_unstuck(
    db: str,
) -> None:
    from mansio_v1.mailbox import MailboxError

    with Mailbox(db) as mb:
        first, second = _claims(mb, 2)
    release = threading.Event()
    entered = threading.Event()

    def stall() -> None:
        entered.set()
        release.wait(30)

    gc = GroupCommitter(db, busy_timeout_ms=300, submit_margin_s=0.3, before_commit=stall)
    errs: dict[str, object] = {}

    def call(name: str, claim: object) -> None:
        try:
            gc.ack(claim)  # type: ignore[arg-type]
        except Exception as exc:  # noqa: BLE001
            errs[name] = exc

    t1 = threading.Thread(target=call, args=("first", first))
    t1.start()
    assert entered.wait(5)
    t2 = threading.Thread(target=call, args=("second", second))
    t2.start()
    time.sleep(0.1)  # second is queued behind the stuck batch
    gc.close()  # bounded join, then fails what is queued
    t1.join(5)
    t2.join(5)
    assert isinstance(errs.get("second"), MailboxError)
    with pytest.raises(MailboxError):
        gc.ack(second)  # closed
    release.set()
    gc._thread.join(5)
    assert not gc._thread.is_alive()  # the stop marker was restored


def test_enqueue_busy_timeout_raises_to_caller_and_leaves_no_row(tmp_path: Path) -> None:
    """A producer whose enqueue loses the write lock past the busy timeout gets
    OperationalError and no row exists (nothing acked, nothing half-written).
    ``MailboxQueue.add`` is this ``Mailbox.enqueue`` call; it is the failure seen
    once per capped N=512 gc cell in the A7 runs."""
    import sqlite3

    path = tmp_path / "q.db"
    holder = sqlite3.connect(path, isolation_level=None)
    try:
        with Mailbox(path, busy_timeout_ms=50) as box:
            holder.execute("BEGIN IMMEDIATE")
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                box.enqueue("p", "x", sender="p", message_id="t1")
            holder.execute("ROLLBACK")
            assert box.list_messages() == []
            # The caller can retry; the retry is the only row.
            assert box.enqueue("p", "x", sender="p", message_id="t1").id == "t1"
            assert [m.id for m in box.list_messages()] == ["t1"]
    finally:
        holder.close()
