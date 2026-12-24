"""Process-wide FIFO writer admission: correctness must not depend on it, it must not starve or leak."""

from __future__ import annotations

import multiprocessing as mp
import os
import sqlite3
import threading
import time

import pytest

import mansio_v1.mailbox as mbx
from mansio_v1.mailbox import Claim, Mailbox, MailboxError, StaleFence


def _mb(path, **kw):
    return Mailbox(path, local_write_admission=True, **kw)


def test_no_os_locks_or_sidecar_files(tmp_path):
    """Architecture rule: production code uses no fcntl/flock; coordination stays in SQLite."""
    assert not hasattr(mbx, "fcntl")
    box = _mb(tmp_path / "m.db")
    box.enqueue("r", "b", message_id="m1")
    box.close()
    assert not any(p.name.endswith("-wlock") for p in tmp_path.iterdir())


def test_gate_released_after_commit_and_rollback(tmp_path):
    box = _mb(tmp_path / "m.db")
    box.enqueue("r", "b", message_id="m1")
    assert not box._gate_held
    with pytest.raises(MailboxError):
        box.ack(Claim("m1", "r", "", "b", "o", 1, 1, 1, 0, 1))
    assert not box._gate_held
    claim = box.claim("r", "o", lease_ms=1000)
    with pytest.raises(RuntimeError):
        with box.fenced_transaction(claim):
            raise RuntimeError("boom")
    assert not box._gate_held
    box.ack(claim)
    assert not box._gate_held
    box.close()


def test_threads_of_one_process_are_admitted_one_at_a_time_without_polling(tmp_path, monkeypatch):
    path = str(tmp_path / "m.db")
    _mb(path).close()
    holders = []
    peak = [0]
    guard = threading.Lock()
    real_acq, real_rel = Mailbox._acquire_gate, Mailbox._release_gate

    def acq(self, deadline):
        real_acq(self, deadline)
        with guard:
            holders.append(1)
            peak[0] = max(peak[0], len(holders))

    def rel(self):
        if self._gate_held:
            with guard:
                holders.pop()
        real_rel(self)

    monkeypatch.setattr(Mailbox, "_acquire_gate", acq)
    monkeypatch.setattr(Mailbox, "_release_gate", rel)
    sleeps = []
    real_sleep = mbx.time.sleep
    monkeypatch.setattr(mbx.time, "sleep", lambda d: (sleeps.append(d), real_sleep(d))[1])

    def work(i):
        box = _mb(path)
        try:
            for j in range(15):
                box.enqueue(f"r{i}", "x", message_id=f"m{i}-{j}")
        finally:
            box.close()

    threads = [threading.Thread(target=work, args=(i,)) for i in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert peak[0] == 1  # never two admitted writers in one process
    assert sleeps == []  # waiting threads blocked in the gate; nobody polled or retried
    check = _mb(path)
    assert len(check.list_messages()) == 16 * 15
    check.close()


def test_gate_wait_is_bounded_by_busy_timeout(tmp_path):
    path = str(tmp_path / "m.db")
    _mb(path).close()
    waiter = _mb(path, busy_timeout_ms=150)
    release = threading.Event()
    inside = threading.Event()

    def hold():
        holder = _mb(path)  # sqlite connections are thread-bound
        with holder._tx():
            inside.set()
            release.wait(10)
        holder.close()

    t = threading.Thread(target=hold)
    t.start()
    inside.wait(5)
    start = time.monotonic()
    with pytest.raises(sqlite3.OperationalError):
        waiter.enqueue("r", "b", message_id="m1")
    assert 0.1 <= time.monotonic() - start < 2.0
    assert not waiter._gate_held
    release.set()
    t.join(5)
    waiter.enqueue("r", "b", message_id="m1")  # gate usable again
    waiter.close()


def _write_from_other_process(path, n, q):
    box = _mb(path, busy_timeout_ms=10_000)
    for i in range(n):
        box.enqueue("xproc", "x", message_id=f"x{os.getpid()}-{i}")
    box.close()
    q.put("ok")


def test_other_processes_still_contend_in_sqlite_and_all_writes_land(tmp_path):
    path = str(tmp_path / "m.db")
    _mb(path).close()
    ctx = mp.get_context("spawn")
    q = ctx.Queue()
    procs = [ctx.Process(target=_write_from_other_process, args=(path, 30, q)) for _ in range(3)]
    for p in procs:
        p.start()
    box = _mb(path)
    for i in range(30):
        box.enqueue("xproc", "x", message_id=f"local-{i}")
    for p in procs:
        p.join(60)
        assert p.exitcode == 0
    assert len(box.list_messages(recipient="xproc")) == 120
    box.close()


def test_concurrent_claim_ack_exactly_once_with_expiry(tmp_path):
    """Hot recipient, many connections, a stale holder: fence/ack stay exact."""
    path = str(tmp_path / "m.db")
    _mb(path).close()
    total = 60
    seed = _mb(path)
    for i in range(total):
        seed.enqueue("hot", "x", message_id=f"m{i}")
    stale = seed.claim("hot", "slow", lease_ms=1)
    acked: list[str] = []
    lock = threading.Lock()

    def work(name: str) -> None:
        box = _mb(path)  # one connection per thread
        try:
            while True:
                c = box.claim("hot", name, lease_ms=2000)
                if c is None:
                    if len(box.list_messages(status="acked")) >= total:
                        return
                    continue
                box.ack(c)
                with lock:
                    acked.append(c.message_id)
        finally:
            box.close()

    threads = [threading.Thread(target=work, args=(f"w{i}",)) for i in range(7)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert sorted(acked) == sorted(f"m{i}" for i in range(total))
    with pytest.raises(StaleFence):
        seed.ack(stale)
    seed.close()


def test_forked_child_is_not_blocked_by_a_gate_held_in_the_parent(tmp_path):
    path = str(tmp_path / "m.db")
    _mb(path).close()
    gate = mbx._gate_for(path)
    held = threading.Event()
    stop = threading.Event()

    def hold():  # a parent thread owns the in-process gate when fork happens
        assert gate.acquire(5)
        try:
            held.set()
            stop.wait(10)
        finally:
            gate.release()

    t = threading.Thread(target=hold)
    t.start()
    held.wait(5)
    ctx = mp.get_context("fork")
    q = ctx.Queue()

    def child():
        box = _mb(path, busy_timeout_ms=2000)
        box.enqueue("r", "b", message_id="from-child")
        q.put("ok")

    p = ctx.Process(target=child)
    p.start()
    p.join(10)
    stop.set()
    t.join(5)
    assert p.exitcode == 0 and q.get(timeout=2) == "ok"


def test_gate_registry_does_not_keep_closed_mailboxes_alive(tmp_path):
    import gc

    path = str(tmp_path / "m.db")
    box = _mb(path)
    key = os.path.realpath(path)
    assert key in mbx._GATES
    box.close()
    del box
    gc.collect()
    assert key not in mbx._GATES


# -- strictly FIFO hand-off (a plain Lock let late arrivals barge and starved waiters) ----------------------


def test_gate_hands_off_in_strict_arrival_order():
    gate = mbx._PathGate()
    assert gate.acquire(1)
    order, ready = [], []

    def waiter(i):
        ready.append(i)
        assert gate.acquire(10)
        order.append(i)
        gate.release()

    threads = []
    for i in range(12):
        t = threading.Thread(target=waiter, args=(i,))
        t.start()
        while len(ready) <= i:  # arrival order is made deterministic
            time.sleep(0.001)
        time.sleep(0.01)  # let it block in acquire() before the next arrives
        threads.append(t)
    gate.release()
    for t in threads:
        t.join(10)
    assert order == list(range(12))


def test_gate_late_arrival_cannot_barge_ahead_of_a_waiter():
    gate = mbx._PathGate()
    assert gate.acquire(1)
    got = []
    first = threading.Thread(target=lambda: (gate.acquire(10), got.append("first"), gate.release()))
    first.start()
    time.sleep(0.05)  # `first` is queued
    gate.release()  # ownership passes to `first` immediately
    assert gate.acquire(0.0) is False  # a newcomer cannot take it while `first` is waking up
    first.join(5)
    assert got == ["first"]
    assert gate.acquire(1)  # free afterwards
    gate.release()


def test_gate_timeout_removes_the_waiter_and_keeps_the_queue_consistent():
    gate = mbx._PathGate()
    assert gate.acquire(1)
    assert gate.acquire(0.05) is False  # times out, must leave the queue
    assert not gate._q
    gate.release()
    assert gate.acquire(0.05)  # still usable; nothing was lost or double-granted
    gate.release()


def test_gate_handoff_race_with_timeout_never_loses_or_duplicates_ownership():
    gate = mbx._PathGate()
    inside = [0]
    peak = [0]
    guard = threading.Lock()

    def work():
        for _ in range(200):
            if gate.acquire(0.001):  # short timeouts provoke hand-off/timeout races
                with guard:
                    inside[0] += 1
                    peak[0] = max(peak[0], inside[0])
                with guard:
                    inside[0] -= 1
                gate.release()

    ts = [threading.Thread(target=work) for _ in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(30)
    assert peak[0] == 1
    assert gate.acquire(1)  # not left held by a lost hand-off
    gate.release()


def test_gate_waiter_interrupted_by_base_exception_does_not_wedge_the_gate(monkeypatch):
    gate = mbx._PathGate()
    assert gate.acquire(1.0)  # holder
    real_wait = threading.Event.wait
    started = threading.Event()
    seen: list[BaseException] = []

    def boom(self, timeout=None):
        if threading.current_thread().name != "gate-waiter":
            return real_wait(self, timeout)
        started.set()
        raise KeyboardInterrupt

    monkeypatch.setattr(threading.Event, "wait", boom)

    def waiter():
        try:
            gate.acquire(5.0)
        except BaseException as exc:  # noqa: BLE001
            seen.append(exc)

    t = threading.Thread(target=waiter, name="gate-waiter")
    t.start()
    t.join(5)
    monkeypatch.setattr(threading.Event, "wait", real_wait)
    assert isinstance(seen[0], KeyboardInterrupt)
    assert len(gate._q) == 0  # the dead waiter is gone
    gate.release()
    assert gate._held is False
    assert gate.acquire(1.0)  # a later writer is admitted
    gate.release()


def test_gate_waiter_interrupted_after_being_handed_ownership_passes_it_on(monkeypatch):
    gate = mbx._PathGate()
    assert gate.acquire(1.0)
    real_wait = threading.Event.wait
    seen: list[BaseException] = []

    def handed_then_boom(self, timeout=None):
        if threading.current_thread().name != "gate-waiter":
            return real_wait(self, timeout)
        gate.release()  # ownership is handed to this waiter, then the wait is interrupted
        raise KeyboardInterrupt

    monkeypatch.setattr(threading.Event, "wait", handed_then_boom)

    def waiter():
        try:
            gate.acquire(5.0)
        except BaseException as exc:  # noqa: BLE001
            seen.append(exc)

    t = threading.Thread(target=waiter, name="gate-waiter")
    t.start()
    t.join(5)
    monkeypatch.setattr(threading.Event, "wait", real_wait)
    assert isinstance(seen[0], KeyboardInterrupt)
    assert gate._held is False and len(gate._q) == 0  # ownership was passed on, not leaked
    assert gate.acquire(1.0)
    gate.release()


def test_nested_write_transaction_on_the_same_mailbox_fails_after_busy_timeout(tmp_path):
    mb = _mb(tmp_path / "mb.db", busy_timeout_ms=300)
    t0 = time.monotonic()
    with mb._tx():
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            with mb._tx():
                pass
    assert 0.25 <= time.monotonic() - t0 < 3.0
    mb.close()


def test_gate_waiter_handed_ownership_as_its_wait_times_out_owns_the_gate(monkeypatch):
    gate = mbx._PathGate()
    assert gate.acquire(1.0)
    real_wait = threading.Event.wait
    out: list[bool] = []

    def handed_then_false(self, timeout=None):
        if threading.current_thread().name != "gate-waiter":
            return real_wait(self, timeout)
        gate.release()  # ownership handed over, but wait() reports a timeout
        return False

    monkeypatch.setattr(threading.Event, "wait", handed_then_false)
    t = threading.Thread(target=lambda: out.append(gate.acquire(5.0)), name="gate-waiter")
    t.start()
    t.join(5)
    monkeypatch.setattr(threading.Event, "wait", real_wait)
    assert out == [True] and gate._held is True and len(gate._q) == 0
    gate.release()
    assert gate._held is False


def test_gate_is_released_when_begin_immediate_times_out_against_another_connection(tmp_path):
    path = tmp_path / "mb.db"
    mb = _mb(path, busy_timeout_ms=100)
    other = sqlite3.connect(path, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    try:
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            mb.enqueue("a", "body")
    finally:
        other.execute("ROLLBACK")
        other.close()
    assert mb._gate is not None and mb._gate._held is False and mb._gate_held is False
    mb.enqueue("a", "body2")  # the gate is free: a later write succeeds
    mb.close()


def test_local_write_admission_is_off_by_default_and_opt_in(tmp_path):
    off = Mailbox(tmp_path / "off.db")
    on = Mailbox(tmp_path / "on.db", local_write_admission=True)
    assert off._gate is None and on._gate is not None
    off.enqueue("a", "x")
    off.close()
    on.close()


def test_queue_passes_local_write_admission_to_its_mailboxes(tmp_path):
    from mansio_v1.scheduler import MailboxQueue

    assert MailboxQueue(tmp_path / "q1.db")._mbox()._gate is None
    assert MailboxQueue(tmp_path / "q2.db", local_write_admission=True)._mbox()._gate is not None
