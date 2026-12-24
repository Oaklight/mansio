"""Graceful-exit fenced release: races, duplicates, journal, SIGTERM vs SIGKILL."""

from __future__ import annotations

import dataclasses
import os
import signal
import sqlite3
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

from mansio_v1.envelope import Envelope
from mansio_v1.mailbox import InvalidTransition, Mailbox, StaleFence
from mansio_v1.runtime import TurnResult
from mansio_v1.worker import AgentWorker
from tests.test_worker import Clock, FakeAdapter, _make

BODY = Envelope(text="job").to_body()


class HookWorker(AgentWorker):
    """Runs ``hooks[stage](worker, **info)`` at a stage (test seam)."""

    def __init__(self, *args, hooks=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.hooks = hooks or {}

    def _on_stage(self, stage, **info):
        hook = self.hooks.get(stage)
        if hook is not None:
            hook(self, **info)


def _worker(tmp_path, clock, adapter=None, **kw):
    db, cas, box = _make(tmp_path, clock)
    adapter = adapter or FakeAdapter()
    w = HookWorker("alice", box, adapter, db_path=db, cas=cas, clock=clock, lease_ms=1000, **kw)
    box.enqueue("alice", BODY, sender="user", message_id="m1")
    return box, w, adapter


def _effects(tmp_path) -> int:
    conn = sqlite3.connect(tmp_path / "mansio.db")
    try:
        return conn.execute("SELECT COUNT(*) FROM runtime_effects").fetchone()[0]
    finally:
        conn.close()


def _row(box, mid="m1"):
    return box.get(mid)


def test_stop_before_claim_claims_nothing(tmp_path: Path) -> None:
    box, w, adapter = _worker(tmp_path, Clock())
    w.request_stop()
    assert w.poll_once().status == "stopping"
    assert _row(box).status == "pending" and _row(box).attempt == 0
    assert adapter.calls == []


def test_stop_after_claim_before_invoke_releases_fenced(tmp_path: Path) -> None:
    box, w, adapter = _worker(
        tmp_path, Clock(), hooks={"claimed": lambda w, **_: w.request_stop()}
    )
    res = w.poll_once()
    row = _row(box)
    assert res.status == "released" and res.message_id == "m1"
    assert row.status == "pending" and row.claim_owner is None
    assert row.fence == res.fence + 1 and row.revision == res.revision + 1
    assert row.attempt == 1  # L1 release preserves the attempt count
    assert adapter.calls == []
    assert _effects(tmp_path) == 0  # no journal row was written
    # A released message is immediately claimable by another worker, no expiry wait.
    other = box.claim("alice", "other-owner", lease_ms=1000)
    assert other is not None and other.attempt == 2


def test_release_loses_to_committed_ack(tmp_path: Path) -> None:
    box, w, _ = _worker(tmp_path, Clock())

    def ack_then_stop(worker, claim, **_):
        box.ack(claim, result="done")  # ACK commits first
        worker.request_stop()

    w.hooks["claimed"] = ack_then_stop
    res = w.poll_once()
    row = _row(box)
    assert res.status == "release_stale"
    assert row.status == "acked" and row.result == "done"
    # fence/revision are exactly what the ACK left: the failed release wrote nothing
    assert (row.fence, row.revision) == (res.fence, res.revision + 1)


def test_release_loses_to_reclaim_after_expiry(tmp_path: Path) -> None:
    clock = Clock()
    box, w, _ = _worker(tmp_path, clock)

    def expire_reclaim_stop(worker, claim, **_):
        clock.advance(1001)
        new = box.claim("alice", "new-owner", lease_ms=5000)
        assert new is not None and new.fence == claim.fence + 1
        worker.request_stop()
        worker.new_claim = new

    w.hooks["claimed"] = expire_reclaim_stop
    res = w.poll_once()
    assert res.status == "release_stale"
    row = _row(box)
    assert row.status == "claimed" and row.claim_owner == "new-owner"
    box.ack(w.new_claim, result="ok")  # the new owner's token still works
    assert _row(box).status == "acked"


def test_duplicate_release_rejected_and_does_not_hit_new_owner(tmp_path: Path) -> None:
    box, _, _ = _worker(tmp_path, Clock())
    claim = box.claim("alice", "o1", lease_ms=1000)
    box.release(claim)
    with pytest.raises(StaleFence):
        box.release(claim)  # same token twice
    new = box.claim("alice", "o2", lease_ms=1000)
    with pytest.raises(StaleFence):
        box.release(claim)  # old token against a new owner
    assert _row(box).claim_owner == "o2"
    box.ack(new, result="ok")
    with pytest.raises((StaleFence, InvalidTransition)):
        box.release(new)  # no release after committed ACK


def test_release_rejects_other_owner_and_stale_revision(tmp_path: Path) -> None:
    box, _, _ = _worker(tmp_path, Clock())
    claim = box.claim("alice", "o1", lease_ms=1000)
    with pytest.raises(StaleFence):
        box.release(dataclasses.replace(claim, owner="o-other"))
    renewed = box.renew(claim, lease_ms=1000)
    with pytest.raises(Exception, match="(?i)revision|conflict"):
        box.release(claim)  # pre-renew token
    box.release(renewed)
    assert _row(box).status == "pending"


def test_expired_lease_cannot_be_released_only_recovered(tmp_path: Path) -> None:
    clock = Clock()
    box, w, _ = _worker(tmp_path, clock)
    claim = box.claim("alice", "o1", lease_ms=100)
    clock.advance(101)
    with pytest.raises(StaleFence):
        box.release(claim)
    assert box.recover_expired(recipient="alice").requeued == 1


def test_stop_during_invoke_finishes_turn_and_acks(tmp_path: Path) -> None:
    holder = {}

    def handler(request, safe_point):
        holder["w"].request_stop()  # signal lands while the adapter runs
        return TurnResult(text="out", reply_to=None)

    box, w, adapter = _worker(tmp_path, Clock(), FakeAdapter(handler))
    holder["w"] = w
    res = w.poll_once()
    assert res.status == "acked" and len(adapter.calls) == 1
    assert _row(box).status == "acked"
    assert w.poll_once().status == "stopping"


def test_adapter_error_after_invoke_start_is_not_released(tmp_path: Path) -> None:
    clock = Clock()

    def handler(request, safe_point):
        raise RuntimeError("boom after possible external effect")

    box, w, _ = _worker(tmp_path, clock, FakeAdapter(handler))
    # Stop arrives after the last release point (right before the adapter runs).
    w.hooks["before_invoke"] = lambda worker, **_: worker.request_stop()
    res = w.poll_once()
    assert res.status == "runtime_error"
    assert _row(box).status == "claimed"  # ambiguous: left to the expiry fallback
    clock.advance(1001)
    assert box.recover_expired(recipient="alice").requeued == 1


def test_journaled_effect_is_acked_not_released(tmp_path: Path) -> None:
    clock = Clock()

    def crash(worker, **_):
        raise KeyboardInterrupt  # process dies after the journal commit, before ACK

    box, w, adapter = _worker(tmp_path, clock, hooks={"after_effect_commit": crash})
    with pytest.raises(KeyboardInterrupt):
        w.poll_once()
    assert len(adapter.calls) == 1 and _effects(tmp_path) == 1
    clock.advance(1001)  # the crashed worker's lease expires
    w2 = HookWorker(
        "alice", box, adapter, db_path=tmp_path / "mansio.db", clock=clock, lease_ms=1000,
        hooks={"claimed": lambda worker, **_: worker.request_stop()},
    )
    res = w2.poll_once()  # claims, sees stop, but the effect is journaled
    assert res.status == "acked" and res.reused_effect
    assert len(adapter.calls) == 1  # not re-invoked
    assert _row(box).status == "acked" and _effects(tmp_path) == 1
    w2.close()


def test_serve_stops_on_sigterm_and_restores_handlers(tmp_path: Path) -> None:
    box, w, _ = _worker(tmp_path, Clock())
    box.ack(box.claim("alice", "x", lease_ms=1000), result="drain")  # idle queue
    prev = signal.getsignal(signal.SIGTERM)
    timer = threading.Timer(0.1, lambda: os.kill(os.getpid(), signal.SIGTERM))
    timer.start()
    w.serve(poll_interval_s=0.01, install_signal_handlers=True)
    timer.join()
    assert w.stop_requested
    assert signal.getsignal(signal.SIGTERM) is prev


def test_serve_rejects_bad_interval_and_non_main_thread(tmp_path: Path) -> None:
    _, w, _ = _worker(tmp_path, Clock())
    with pytest.raises(ValueError):
        w.serve(poll_interval_s=0)
    errors = []

    def run():
        try:
            w.serve(install_signal_handlers=True)
        except ValueError as exc:
            errors.append(exc)

    t = threading.Thread(target=run)
    t.start()
    t.join()
    assert errors


# -- real processes: SIGTERM releases, SIGKILL waits for expiry ---------------

CHILD = textwrap.dedent(
    """
    import sys, time
    from pathlib import Path
    from mansio_v1.mailbox import Mailbox
    from mansio_v1.worker import AgentWorker
    from tests.test_worker import FakeAdapter

    db, marker, lease = sys.argv[1], sys.argv[2], int(sys.argv[3])

    class W(AgentWorker):
        def _on_stage(self, stage, **info):
            if stage == "claimed":
                Path(marker).write_text("claimed")
                while not self.stop_requested:  # SIGTERM flips this; SIGKILL never returns
                    time.sleep(0.005)

    box = Mailbox(db)
    w = W("alice", box, FakeAdapter(), db_path=db, lease_ms=lease)
    w.serve(poll_interval_s=0.01, install_signal_handlers=True)
    """
)


def _spawn(tmp_path: Path, lease_ms: int):
    db = tmp_path / "proc.db"
    Mailbox(db).enqueue("alice", BODY, sender="user", message_id="m1")
    marker = tmp_path / "marker"
    root = Path(__file__).resolve().parents[1]
    env = dict(os.environ, PYTHONPATH=f"{root / 'src'}{os.pathsep}{root}")
    proc = subprocess.Popen(
        [sys.executable, "-c", CHILD, str(db), str(marker), str(lease_ms)],
        env=env, cwd=root,
    )
    deadline = time.monotonic() + 20
    while not marker.exists():
        assert time.monotonic() < deadline and proc.poll() is None, "child did not claim"
        time.sleep(0.01)
    return db, proc


def test_sigterm_releases_immediately_sigkill_waits_for_expiry(tmp_path: Path) -> None:
    # SIGTERM: released well before the (long) lease expires.
    d1 = tmp_path / "term"
    d1.mkdir()
    db, proc = _spawn(d1, lease_ms=60_000)
    t0 = time.monotonic()
    proc.send_signal(signal.SIGTERM)
    assert proc.wait(timeout=30) == 0
    term_latency = time.monotonic() - t0
    box = Mailbox(db)
    row = box.get("m1")
    assert row.status == "pending" and row.claim_owner is None
    assert term_latency < 5  # far below the 60 s lease
    assert box.claim("alice", "next", lease_ms=1000) is not None

    # SIGKILL: the claim stays until the lease expires, then expiry recovers it.
    d2 = tmp_path / "kill"
    d2.mkdir()
    lease = 3000
    db, proc = _spawn(d2, lease_ms=lease)
    t_kill = time.monotonic()
    proc.kill()
    proc.wait()
    box = Mailbox(db)
    assert box.get("m1").status == "claimed"
    assert box.claim("alice", "next", lease_ms=1000) is None  # fenced out until expiry
    time.sleep(max(0.0, lease / 1000 - (time.monotonic() - t_kill)) + 0.2)
    assert box.claim("alice", "next", lease_ms=1000) is not None


def test_serve_backs_off_when_budget_exhausted(tmp_path: Path, monkeypatch) -> None:
    from mansio_v1.runtime import WakeBudget

    db, cas, box = _make(tmp_path, Clock())
    w = AgentWorker("alice", box, FakeAdapter(), db_path=db, cas=cas, clock=Clock(),
                    budget=WakeBudget(max_turns=1, window_ms=10**9))
    for i in range(3):
        box.enqueue("alice", BODY, sender="user", message_id=f"b{i}")
    sleeps = []
    polls = []
    real_poll = w.poll_once

    def poll():
        polls.append(1)
        if len(polls) >= 6:
            w.request_stop()
        return real_poll()

    monkeypatch.setattr(w, "poll_once", poll)
    monkeypatch.setattr("mansio_v1.worker.time.sleep", sleeps.append)
    w.serve(poll_interval_s=0.01)
    assert len(sleeps) >= 4  # exhausted-budget polls sleep instead of spinning


# -- repeated release vs max_attempts (semantics pinned, not changed) ---------


def _box(tmp_path, clock, max_attempts=3):
    box = Mailbox(tmp_path / "ma.db", clock=clock, max_attempts=max_attempts)
    box.enqueue("alice", BODY, sender="user", message_id="m1")
    return box


def test_repeated_release_keeps_attempt_and_never_dead_letters_by_itself(tmp_path: Path) -> None:
    clock = Clock()
    box = _box(tmp_path, clock, max_attempts=3)
    for i in range(1, 6):  # more releases than max_attempts
        claim = box.claim("alice", "o", lease_ms=100)
        assert claim.attempt == i  # release preserves attempt; the next claim adds one
        box.release(claim)
        row = _row(box)
        assert row.status == "pending" and row.attempt == i
    clock.advance(10_000)  # time passing alone changes nothing for a pending row
    assert box.recover_expired(recipient="alice").dead == 0
    final = box.claim("alice", "o", lease_ms=100)
    assert final.attempt == 6 > 3
    box.ack(final, result="ok")  # still processable and ACKable past max_attempts
    assert _row(box).status == "acked"


def test_after_max_releases_next_expiry_dead_letters(tmp_path: Path) -> None:
    """Documented consequence: releases spend the crash-retry budget.

    This is past the tight boundary; see the max_attempts - 1 test below.
    """
    clock = Clock()
    box = _box(tmp_path, clock, max_attempts=3)
    for _ in range(3):
        box.release(box.claim("alice", "o", lease_ms=100))
    box.claim("alice", "crashy", lease_ms=100)  # attempt 4, then the worker dies
    clock.advance(101)
    report = box.recover_expired(recipient="alice")
    assert (report.requeued, report.dead) == (0, 1)
    assert _row(box).status == "dead"


def test_after_max_minus_one_releases_next_expiry_dead_letters(tmp_path: Path) -> None:
    """Tight budget boundary (#662): M-1 releases leave the next claim final."""
    clock = Clock()
    box = _box(tmp_path, clock, max_attempts=3)
    for _ in range(2):  # max_attempts - 1 releases
        box.release(box.claim("alice", "o", lease_ms=100))
    final = box.claim("alice", "crashy", lease_ms=100)  # attempt 3 == max_attempts
    assert final.attempt == 3
    clock.advance(101)
    report = box.recover_expired(recipient="alice")
    assert (report.requeued, report.dead) == (0, 1)
    assert _row(box).status == "dead"


def test_release_below_budget_still_allows_expiry_retry(tmp_path: Path) -> None:
    clock = Clock()
    box = _box(tmp_path, clock, max_attempts=3)
    box.release(box.claim("alice", "o", lease_ms=100))  # attempt 1 spent
    box.claim("alice", "crashy", lease_ms=100)  # attempt 2, crash
    clock.advance(101)
    assert box.recover_expired(recipient="alice").requeued == 1
    assert _row(box).status == "pending"


def test_worker_graceful_restarts_do_not_exceed_attempt_accounting(tmp_path: Path) -> None:
    """Each worker-level graceful release adds exactly one attempt; none are lost."""
    clock = Clock()
    db, cas, box = _make(tmp_path, clock)
    box.enqueue("alice", BODY, sender="user", message_id="m1")
    for n in range(1, 5):
        w = HookWorker(
            "alice", box, FakeAdapter(), db_path=db, cas=cas, clock=clock, lease_ms=1000,
            hooks={"claimed": lambda worker, **_: worker.request_stop()},
        )
        assert w.poll_once().status == "released"
        assert _row(box).attempt == n and _row(box).status == "pending"
        w.close()
    w = AgentWorker("alice", box, FakeAdapter(), db_path=db, cas=cas, clock=clock, lease_ms=1000)
    assert w.poll_once().status == "acked"  # 5th run completes normally
    w.close()


def test_serve_restores_c_level_handler_and_partial_install(tmp_path: Path, monkeypatch) -> None:
    _, w, _ = _worker(tmp_path, Clock())
    calls = []
    real = signal.signal

    def fake(signum, handler):
        calls.append((signum, handler))
        if handler is not signal.SIG_DFL and signum == signal.SIGINT and len(calls) == 2:
            raise OSError("cannot install SIGINT")
        return None if signum == signal.SIGTERM else real(signum, handler)

    monkeypatch.setattr("mansio_v1.worker.signal.signal", fake)
    with pytest.raises(OSError):
        w.serve(poll_interval_s=0.01, install_signal_handlers=True)
    # SIGTERM was installed, SIGINT failed: SIGTERM is restored (None -> SIG_DFL).
    assert calls[-1] == (signal.SIGTERM, signal.SIG_DFL)


def test_second_signal_restores_previous_handler(tmp_path: Path) -> None:
    _, w, _ = _worker(tmp_path, Clock())
    seen = []
    prev = signal.signal(signal.SIGTERM, lambda *a: seen.append("prev"))
    try:
        # Park the loop in a hook so a second signal can arrive mid-serve.
        w.hooks["claimed"] = lambda worker, **_: (
            os.kill(os.getpid(), signal.SIGTERM), os.kill(os.getpid(), signal.SIGTERM)
        )
        w.serve(poll_interval_s=0.01, install_signal_handlers=True)
        assert seen == ["prev"]  # 2nd signal reached the previous handler
        assert signal.getsignal(signal.SIGTERM) is not None
    finally:
        signal.signal(signal.SIGTERM, prev)
