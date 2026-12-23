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
