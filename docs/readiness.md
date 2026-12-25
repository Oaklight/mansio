# Shared multiplexed readiness

`mansio_v1.readiness.ReadinessHub` is an opt-in L2 scheduling aid for many
logical agents. It replaces per-agent idle polling with bounded shared scans;
it does **not** replace the mailbox, scheduler, or worker execution path.

## Ownership and durability

- The hub performs read-only activity/dependency scans on one dedicated thread
  and one `Mailbox` connection per hub. Logical agents own no hub thread or
  connection while idle.
- The hub never claims, ACKs, releases, recovers leases, or executes agent
  functions. The elastic/worker adapter calls the unchanged
  `MailboxQueue.claim/done/release` methods on its own bounded DB pool.
- `Mailbox.inbox_activity()` is only a batched snapshot. Existing `BEGIN
  IMMEDIATE` claim/ACK transactions, owner/fence/revision/lease checks,
  dependency checks, WAL, and `synchronous=FULL` remain authoritative.
- Delivery remains at-least-once through the existing lease/recovery protocol.
  A readiness hint is never delivery proof.

## Adapter contract

```python
hub = ReadinessHub(db_path, min_interval_s=0.02, max_interval_s=1.0)
subscription = hub.subscribe(agent_id, project_id)  # on the hub loop before start
async with hub:
    status = await subscription.wait()
    if status is WaitStatus.CLOSED:
        return  # no claim and no claim_finished call
    task = None
    try:
        task = await db_pool.run(queue.claim, agent_id, project_id)
        # Execute and ACK/release through the existing receipt path.
    finally:
        subscription.claim_finished(claimed=task is not None)
```

- Register each `(agent_id, project_id)` pair once. `READY` means a
  dependency-ready row was observed; `RETRY` means an expired claim was
  observed. Both permit a normal claim attempt and differ only in backoff.
- Every `READY`/`RETRY` result requires exactly one `claim_finished` call in
  `finally`, including claim exceptions (`claimed=False`). This returns the
  internal single-flight credit; the hub never sees the durable receipt.
- `CLOSED` requires no feedback and prohibits a new claim. Hub close wakes all
  waiters. Late feedback after close still releases internal credit on the hub
  thread without raising. Cancellation racing a dispatched wait returns an
  undelivered credit automatically.
- The hub enforces single-flight across all project subscriptions belonging to
  one logical agent. The adapter's agent loop must still be sequential.
- `notify(agent_id, project_id)` is a thread-safe targeted hint for a known
  inbox. After ACK/release, use identity-free `notify()` because dependencies
  may cross projects. Notifications are optional for correctness: periodic
  scans reconcile external producers and missed hints.

## Bounds and backoff

Activity scans are chunked below SQLite's legacy variable limit. Dependency
scans have configurable page, per-project row, project-per-tick, and hint caps.
Cursors continue through blocked pages and wrap, preventing a blocked prefix
from permanently hiding a ready tail. Wakes are capped by observed ready rows
and currently idle waiters.

Empty claims and fully blocked scans increase per-project exponential backoff,
capped by `max_interval_s`. Successful claims and explicit hints reset the
relevant backoff. Global idle intervals also adapt within the configured
bounds. When no logical agent is waiting, database scans stop; a new waiter or
claim feedback wakes the scanner. These are scheduling policies only and do
not change durable semantics.

`hub.snapshot()` exposes scan, row, dependency lookup, hint, feedback, backoff,
and no-capacity counters for diagnostics. Formal latency/CPU/RSS/thread
measurements belong to the external benchmark harness, not this module.

## Scope and evidence

The module does not change `AgentSpec`, `Task`, `MailboxQueue`,
`BipartiteScheduler`, or `AgentWorker`. It does not claim to fix pre-existing
claim-path races or to provide exactly-once execution. Tiny offline correctness
tests cover dependencies, stale hints, expiry/stale ACK rejection,
cancellation, single-flight, external producers, and shutdown. No formal
lambda10 scale or CPU result is implied by those tests.
