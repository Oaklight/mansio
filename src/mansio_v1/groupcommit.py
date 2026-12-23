"""Optional durable group commit for mailbox claim / ACK / renew.

Many callers (threads of one process) submit operations; a single committer
thread owns one :class:`~mansio_v1.mailbox.Mailbox` connection and applies a
batch in ONE ``BEGIN IMMEDIATE`` transaction, so one fsync (``synchronous=FULL``
is unchanged) covers the whole batch.

Guarantees, each enforced by the same in-transaction code the single-operation
methods use:

* **Durability before acknowledgement.** A caller's call returns only after the
  batch COMMIT succeeded. If the process dies before COMMIT nothing from the
  batch is durable and no caller was told otherwise, so every claim is still
  ``claimed`` and recovers by lease expiry.
* **Per-operation isolation.** Each op runs in its own SAVEPOINT. A stale fence,
  an expired lease, an id conflict or a bad successor fails that op alone; the
  others still commit. A failed BEGIN or COMMIT fails all of them.
* **Fencing and atomic ACK + successors** are checked inside the batch
  transaction at execution time (the lease is evaluated then, not at submit).
* **Notify only after commit.** ``on_commit`` callbacks run after a successful
  COMMIT, only for ops that succeeded; a callback error never affects the
  result of any op.
* **Bounded window.** A batch closes at ``max_batch`` operations or
  ``window_ms`` after its first operation. ``window_ms=0`` adds no delay: only
  operations already queued are batched (batching then comes from commits
  overlapping with arrivals).

It is off unless a caller constructs it. Callers that need strictly
independent connections keep using ``Mailbox`` directly.
"""

from __future__ import annotations

import logging
import os
import queue
import threading
import time
import weakref
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Self

from mansio_v1.mailbox import (
    Claim,
    Mailbox,
    MailboxError,
    Message,
    OutgoingMessage,
)

_LOG = logging.getLogger(__name__)
_STOP = object()
_LIVE: weakref.WeakSet[GroupCommitter] = weakref.WeakSet()


def _after_fork_in_child() -> None:
    # Threads do not survive fork: a committer inherited by the child has no
    # thread. Mark it dead so every call fails at once instead of hanging.
    for committer in list(_LIVE):
        committer._mark_dead("group committer is not usable after fork")


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork_in_child)


@dataclass(frozen=True)
class GroupCommitConfig:
    """Batching bounds. ``window_ms=0`` means no added latency."""

    window_ms: float = 0.0
    max_batch: int = 64

    def __post_init__(self) -> None:
        if self.window_ms < 0:
            raise ValueError("window_ms must be non-negative")
        if self.max_batch < 1:
            raise ValueError("max_batch must be at least 1")


@dataclass
class GroupCommitStats:
    batches: int = 0
    ops: int = 0
    failed_ops: int = 0
    max_batch_seen: int = 0


class _Item:
    __slots__ = ("future", "on_commit", "op")

    def __init__(
        self,
        op: Callable[[Any], object],
        on_commit: Callable[[object], None] | None,
    ) -> None:
        self.op = op
        self.future: Future[object] = Future()
        self.on_commit = on_commit


class GroupCommitter:
    """Single-writer batcher over one mailbox database file."""

    def __init__(
        self,
        path: str | Path,
        *,
        config: GroupCommitConfig | None = None,
        clock: Callable[[], int] | None = None,
        max_attempts: int = 3,
        busy_timeout_ms: int = 10_000,
        before_commit: Callable[[], None] | None = None,
        submit_margin_s: float = 1.0,
    ) -> None:
        # A caller never waits longer than busy_timeout + window + margin: a
        # dead or stuck committer surfaces as MailboxError, not a hang.
        self._wait_s = (
            busy_timeout_ms / 1000.0
            + (config.window_ms if config else 0.0) / 1000.0
            + submit_margin_s
        )
        self._config = config or GroupCommitConfig()
        self._before_commit = before_commit  # test hook: crash/failure injection
        self.stats = GroupCommitStats()
        self._q: queue.Queue[object] = queue.Queue()
        self._lock = threading.Lock()
        self._closed = False
        self._ready = threading.Event()
        self._init_error: BaseException | None = None
        self._thread = threading.Thread(
            target=self._run,
            args=(str(path), clock, max_attempts, busy_timeout_ms),
            name="mansio-group-commit",
            daemon=True,
        )
        self._thread.start()
        self._ready.wait()
        if self._init_error is not None:
            raise self._init_error
        _LIVE.add(self)

    # -- public operations (block until the batch is durable) ---------------

    def ack(
        self,
        claim: Claim,
        *,
        result: str | None = None,
        next_messages: Iterable[OutgoingMessage] = (),
        on_commit: Callable[[Message], None] | None = None,
    ) -> Message:
        op = self._mb.op_ack(claim, result, next_messages)
        return self._submit(op, on_commit)  # type: ignore[return-value]

    def renew(
        self,
        claim: Claim,
        *,
        lease_ms: int,
        on_commit: Callable[[Claim], None] | None = None,
    ) -> Claim:
        op = self._mb.op_renew(claim, lease_ms)
        return self._submit(op, on_commit)  # type: ignore[return-value]

    def claim_specific(
        self,
        message_id: str,
        recipient: str,
        owner: str,
        *,
        lease_ms: int,
        on_commit: Callable[[Claim | None], None] | None = None,
    ) -> Claim | None:
        op = self._mb.op_claim_specific(message_id, recipient, owner, lease_ms)
        return self._submit(op, on_commit)  # type: ignore[return-value]

    def claim_first_of(
        self,
        message_ids: Sequence[str],
        recipient: str,
        owner: str,
        *,
        lease_ms: int,
        on_commit: Callable[[Claim | None], None] | None = None,
    ) -> Claim | None:
        op = self._mb.op_claim_first_of(message_ids, recipient, owner, lease_ms)
        return self._submit(op, on_commit)  # type: ignore[return-value]

    def close(self) -> None:
        """Commit what is already queued, then stop; fail whatever cannot finish."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._q.put(_STOP)
        self._thread.join(timeout=self._wait_s)
        self._drain_failed()  # a stuck committer must not strand queued callers
        if self._thread.is_alive():
            # The drain may have consumed the stop marker; put it back so the
            # thread exits instead of blocking on an empty queue once unstuck.
            self._q.put(_STOP)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- internals -----------------------------------------------------------

    def _submit(
        self, op: Callable[[Any], object], on_commit: Callable[[Any], None] | None
    ) -> object:
        item = _Item(op, on_commit)
        with self._lock:
            if self._closed:
                raise MailboxError(self._closed_reason)
            self._q.put(item)
        try:
            return item.future.result(timeout=self._wait_s)
        except FutureTimeout:
            if item.future.cancel():
                # Never started: it will be skipped, nothing was written.
                raise MailboxError("group commit timed out; operation not applied") from None
            raise MailboxError(
                "group commit timed out; outcome unknown (the batch may still commit)"
            ) from None

    def _mark_dead(self, reason: str) -> None:
        self._closed_reason = reason
        self._closed = True
        # A lock held by a parent thread at fork time stays locked in the child.
        self._lock = threading.Lock()

    _closed_reason = "group committer is closed"

    def _run(
        self,
        path: str,
        clock: Callable[[], int] | None,
        max_attempts: int,
        busy_timeout_ms: int,
    ) -> None:
        try:
            # Op builders only use the helper methods, never the connection.
            self._mb = Mailbox(
                path,
                clock=clock,
                max_attempts=max_attempts,
                busy_timeout_ms=busy_timeout_ms,
            )
        except BaseException as exc:  # noqa: BLE001
            self._init_error = exc
            self._ready.set()
            return
        self._ready.set()
        try:
            self._loop()
        finally:
            with self._lock:
                self._closed = True
            self._drain_failed()
            self._mb.close()

    def _collect(self, first: _Item) -> tuple[list[_Item], bool]:
        cfg = self._config
        batch = [first]
        deadline = time.monotonic() + cfg.window_ms / 1000.0
        stop = False
        while len(batch) < cfg.max_batch:
            try:
                if cfg.window_ms > 0:
                    nxt = self._q.get(timeout=max(deadline - time.monotonic(), 0.0))
                else:
                    nxt = self._q.get_nowait()
            except queue.Empty:
                break
            if nxt is _STOP:
                stop = True
                break
            batch.append(nxt)  # type: ignore[arg-type]
        return batch, stop

    def _loop(self) -> None:
        while True:
            first = self._q.get()
            if first is _STOP:
                return
            batch: list[_Item] = []
            try:
                batch, stop = self._collect(first)  # type: ignore[arg-type]
                # Drop callers that already timed out and cancelled.
                batch = [i for i in batch if i.future.set_running_or_notify_cancel()]
                if batch:
                    self._commit(batch)
            except BaseException as exc:
                err = MailboxError(f"group committer failed: {exc!r}")
                for item in batch:
                    if not item.future.done():
                        item.future.set_exception(err)
                raise
            if stop:
                return

    def _commit(self, batch: list[_Item]) -> None:
        try:
            outcomes = self._mb.apply_batch(
                [i.op for i in batch], before_commit=self._before_commit
            )
        except BaseException as exc:
            for item in batch:
                item.future.set_exception(
                    exc if isinstance(exc, Exception) else MailboxError(repr(exc))
                )
            raise
        st = self.stats
        st.batches += 1
        st.ops += len(batch)
        st.max_batch_seen = max(st.max_batch_seen, len(batch))
        # COMMIT has succeeded for every ok outcome: notify, then resolve.
        for item, (ok, value) in zip(batch, outcomes):
            if not ok:
                st.failed_ops += 1
                item.future.set_exception(value)  # type: ignore[arg-type]
                continue
            if item.on_commit is not None:
                try:
                    item.on_commit(value)
                except Exception:  # noqa: BLE001
                    _LOG.exception("group-commit on_commit callback failed")
            item.future.set_result(value)

    def _drain_failed(self) -> None:
        err = MailboxError("group committer stopped")
        while True:
            try:
                item = self._q.get_nowait()
            except queue.Empty:
                return
            if isinstance(item, _Item) and item.future.set_running_or_notify_cancel():
                item.future.set_exception(err)

