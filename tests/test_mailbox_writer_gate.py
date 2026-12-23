"""Advisory writer gate: correctness must not depend on it, and it must not leak."""

from __future__ import annotations

import fcntl
import multiprocessing as mp
import os
import sqlite3
import threading

import pytest

from mansio_v1.mailbox import Claim, Mailbox, MailboxError, StaleFence


def _hold_gate_then_die(path: str, ready) -> None:
    fd = os.open(path + "-wlock", os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    ready.set()
    os._exit(0)  # no unlock, no close: the kernel must release the flock


def test_gate_released_after_commit_and_rollback(tmp_path):
    box = Mailbox(tmp_path / "m.db")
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


def test_gate_file_is_owner_only(tmp_path):
    Mailbox(tmp_path / "m.db").close()
    assert (os.stat(tmp_path / "m.db-wlock").st_mode & 0o777) == 0o600


def test_crashed_gate_holder_does_not_block_writers(tmp_path):
    path = str(tmp_path / "m.db")
    box = Mailbox(path, busy_timeout_ms=3000)
    ctx = mp.get_context("fork")
    ready = ctx.Event()
    proc = ctx.Process(target=_hold_gate_then_die, args=(path, ready))
    proc.start()
    ready.wait(5)
    proc.join(5)
    box.enqueue("r", "b", message_id="m1")  # would hang/time out if flock leaked
    box.close()


def test_gate_wait_is_bounded_by_busy_timeout(tmp_path):
    path = str(tmp_path / "m.db")
    box = Mailbox(path, busy_timeout_ms=100)
    fd = os.open(path + "-wlock", os.O_RDWR)
    fcntl.flock(fd, fcntl.LOCK_EX)  # separate open file description: contends
    try:
        with pytest.raises(sqlite3.OperationalError):
            box.enqueue("r", "b", message_id="m1")
    finally:
        os.close(fd)
    assert not box._gate_held
    box.enqueue("r", "b", message_id="m1")
    box.close()


def test_concurrent_claim_ack_exactly_once_with_expiry(tmp_path):
    """Hot recipient, many connections, a stale holder: fence/ack stay exact."""
    path = str(tmp_path / "m.db")
    Mailbox(path).close()
    total = 60
    seed = Mailbox(path)
    for i in range(total):
        seed.enqueue("hot", "x", message_id=f"m{i}")
    stale = seed.claim("hot", "slow", lease_ms=1)
    acked: list[str] = []
    lock = threading.Lock()

    def work(name: str) -> None:
        box = Mailbox(path)  # one connection per thread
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


# -- process-wide admission (v2): threads block instead of polling --------------------------------


def test_threads_of_one_process_are_admitted_one_at_a_time_without_polling(tmp_path, monkeypatch):
    import mansio_v1.mailbox as mbx

    path = str(tmp_path / "m.db")
    Mailbox(path).close()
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
        box = Mailbox(path)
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
    assert sleeps == []  # waiting threads blocked on the lock; nobody polled or retried
    check = Mailbox(path)
    assert len(check.list_messages()) == 16 * 15
    check.close()


def test_process_lock_wait_is_bounded_by_busy_timeout(tmp_path):
    import time as _t

    path = str(tmp_path / "m.db")
    Mailbox(path).close()
    waiter = Mailbox(path, busy_timeout_ms=150)
    release = threading.Event()
    inside = threading.Event()

    def hold():
        holder = Mailbox(path)  # sqlite connections are thread-bound
        with holder._tx():
            inside.set()
            release.wait(10)
        holder.close()

    t = threading.Thread(target=hold)
    t.start()
    inside.wait(5)
    start = _t.monotonic()
    with pytest.raises(sqlite3.OperationalError):
        waiter.enqueue("r", "b", message_id="m1")
    assert 0.1 <= _t.monotonic() - start < 2.0
    assert not waiter._gate_held
    release.set()
    t.join(5)
    waiter.enqueue("r", "b", message_id="m1")  # gate usable again
    waiter.close()


def test_forked_child_is_not_blocked_by_a_lock_held_in_the_parent(tmp_path):
    import mansio_v1.mailbox as mbx

    path = str(tmp_path / "m.db")
    Mailbox(path).close()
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
        box = Mailbox(path, busy_timeout_ms=2000)
        box.enqueue("r", "b", message_id="from-child")
        q.put("ok")

    p = ctx.Process(target=child)
    p.start()
    p.join(10)
    stop.set()
    t.join(5)
    assert p.exitcode == 0 and q.get(timeout=2) == "ok"


def test_constructor_failure_does_not_leak_the_gate_fd(tmp_path, monkeypatch):
    before = len(os.listdir("/proc/self/fd"))

    def boom(self):
        raise RuntimeError("schema failed")

    monkeypatch.setattr(Mailbox, "_init_schema", boom)
    with pytest.raises(RuntimeError):
        Mailbox(tmp_path / "m.db")
    assert len(os.listdir("/proc/self/fd")) == before


def test_gate_registry_does_not_keep_closed_mailboxes_alive(tmp_path):
    import gc

    import mansio_v1.mailbox as mbx

    path = str(tmp_path / "m.db")
    box = Mailbox(path)
    key = os.path.realpath(path)
    assert key in mbx._GATES
    box.close()
    del box
    gc.collect()
    assert key not in mbx._GATES


# -- v3: strictly FIFO hand-off (a plain Lock let late arrivals barge and starved waiters) -----------------


def test_gate_hands_off_in_strict_arrival_order():
    import time as _t

    import mansio_v1.mailbox as mbx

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
            _t.sleep(0.001)
        _t.sleep(0.01)  # let it block in acquire() before the next arrives
        threads.append(t)
    gate.release()
    for t in threads:
        t.join(10)
    assert order == list(range(12))


def test_gate_late_arrival_cannot_barge_ahead_of_a_waiter():
    import time as _t

    import mansio_v1.mailbox as mbx

    gate = mbx._PathGate()
    assert gate.acquire(1)
    got = []
    first = threading.Thread(target=lambda: (gate.acquire(10), got.append("first"), gate.release()))
    first.start()
    _t.sleep(0.05)  # `first` is queued
    gate.release()  # ownership passes to `first` immediately
    assert gate.acquire(0.0) is False  # a newcomer cannot take it while `first` is waking up
    first.join(5)
    assert got == ["first"]
    assert gate.acquire(1)  # free afterwards
    gate.release()


def test_gate_timeout_removes_the_waiter_and_keeps_the_queue_consistent():
    import mansio_v1.mailbox as mbx

    gate = mbx._PathGate()
    assert gate.acquire(1)
    assert gate.acquire(0.05) is False  # times out, must leave the queue
    assert not gate._q
    gate.release()
    assert gate.acquire(0.05)  # still usable; nothing was lost or double-granted
    gate.release()


def test_gate_handoff_race_with_timeout_never_loses_or_duplicates_ownership():
    import mansio_v1.mailbox as mbx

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
