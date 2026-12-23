# A7 poll: shared polling hub (`mansio_v1.hub.AgentHub`)

Status: implementation `已完成`, local unit tests `已验证`; lambda10 evidence `进行中` (see `RESULTS.md` when present).

## What changes
Thread-per-agent polling (one thread + one SQLite connection + several queries per agent per interval) is replaced, for
callers that opt in, by one poller and `db_threads` connections:
- one tick = `Mailbox.pending_counts(recipients)` + `Mailbox.expired_recipients(recipients)` over the hub's subscribed inboxes only (index seeks on `(recipient, status)`; cost follows pending rows, not table size or history), then `recover_expired(recipient=r)` for each inbox with an expired lease;
- per inbox with pending rows, claims run **serially** (`_drain`), at most `pending` attempts; the first claim that finds
  nothing ready ends the attempt and the inbox is not retried before the next interval;
- all DB calls (scan, claim, ACK, release) run on `db_threads` threads, each with one `Mailbox` (via `MailboxQueue`'s
  thread-local), so connections do not grow with agents;
- `async def` agent functions run on the loop (no thread while waiting); sync functions run on a work pool.
Unchanged: `synchronous=FULL`, WAL, claim/ACK code paths (`MailboxQueue.claim/done/release`, `Mailbox.claim_specific/ack`),
fence/lease/revision checks, dependency readiness lookups. Only addition outside `hub.py`: read-only `Mailbox.pending_counts()`.
Not changed here: write admission (`_begin_immediate`), PRAGMAs, SQL bodies (other A7 branches).

## Review questions -> behaviour -> test
| question | behaviour | test |
|---|---|---|
| agent raises (incl. builtin `TimeoutError`) | ACKed as `error:<exc>` (same as `BipartiteScheduler`); not released | `test_agent_exception_acks_error_outcome` |
| agent task cancelled / hub stopped with `cancel_inflight=True` | claim released at once through fenced `release`; old receipt's ACK is rejected | `test_cancel_inflight_releases_claim_and_fences_old_receipt` |
| hub shutdown, claims in flight (default) | claims still being taken are released; running agents finish and ACK before `run()` returns; DB-thread connections are closed, then the pools stop (no `Task.cancel` is used) | `test_default_shutdown_lets_inflight_task_finish_and_ack`, `test_many_agents_few_connections_and_dependency_order` (no thread left) |
| agent hard crash / process kill | lease expiry; recovered by the scan; stale ACK rejected | `test_expired_lease_is_recovered_and_stale_ack_fenced` |
| async agent timeout (`task_timeout_s`) | claim released (fenced), another attempt retries; late result of a sync thread is discarded | `test_async_timeout_releases_and_another_agent_retries` |
| fairness with `db_threads` < busy agents | DB executor is FIFO; agents rotate within an inbox; no inbox starved | `test_fairness_with_fewer_db_threads_than_busy_agents` |
| stale/over-reported `pending_counts` | one failed claim per inbox per interval (not one per idle agent) | `test_stale_pending_counts_cost_one_claim_per_interval` |
| multi-process hubs on one DB | `claim_specific` re-validates under the write lock; no double ACK | `test_hub_in_a_second_process_shares_the_database` |
| independent non-hub claimer | same | `test_independent_process_style_claimer_never_double_acks` |
| wake hint loss / external producer | `notify()` only shortens the wait; the interval scan is the source of truth | `test_missed_hint_and_external_producer_are_reconciled`, `test_notify_without_running_loop_is_a_noop_and_polling_still_delivers` |
| dependency isolation | readiness is still checked per scanned row via `acked_ids`; dependent never claimed early | `test_many_agents_few_connections_and_dependency_order` |

Known limits: a sync agent function cannot be interrupted (its thread runs to completion; the result is discarded after a
timeout); `cancel_inflight` cancels only async functions' tasks. The scan is scoped to the hub's own inboxes (index seeks), so its cost does not grow with acked history
(`test_scoped_scan_queries_use_the_inbox_index_and_ignore_history`); the remaining hub CPU cost is not identified (see RESULTS.md). No back-pressure on the number of
simultaneously busy agents beyond the work pool size. Hub-level delivery is at-least-once (lease expiry), not exactly-once.

## Measurement plan (frozen before data; preregistered thresholds in `research/a7_perf/PREREGISTRATION.md`)
Harness: `research/a7_poll/run.py` wraps the unchanged `research/v1_scale` runner; hub systems start `research.a7_poll.shard`.
Arms (same tree, same host window, interleaved by the runner's seeded shuffle): `mansio` (thread-per-agent, = main plus the
read-only method), `mansio_hub`, `indexed_pl` (scale's matched baseline with per-process write mutex) in `a7_main`;
`mansio` under the writelock branch `a001f9e5` source in `a7_wlock` (so the hub is not credited for what an in-process
admission lock also fixes); `a7_ablate` at H=0: `mansio_hub` (8 DB threads/shard), `mansio_hub_db128` (same poller, 128 DB
threads/shard: isolates bounded connections), `mansio_hub_thr` (work on a thread pool: isolates async work); `a7_faults`
crash/pause. Reported per cell next to tps and p99: `lock.calls` (BEGIN IMMEDIATE attempts), lock wait, CPU ms/task,
claim-hit p50/p95/p99, ready-wait p95, threads per shard, RSS, connections opened.
Caveat: `mansio_hub*` agents' simulated work is `asyncio.sleep` (or `time.sleep` in `_thr`), the baseline uses `time.sleep`
in a thread per agent; this is the point of the comparison (waiting agents hold no thread) and `_thr` separates it.

## Execution model and comparator status (read before comparing numbers)
- **Different execution model.** The hub is not a drop-in for the thread-per-agent harness. Logical agents are records on one poller;
  an agent holds no thread or connection while idle or (for `async def` functions) while working. The workload therefore needed this
  adaptation, in `research/a7_poll/shard.py` only: (1) the simulated 2 s of work is `await asyncio.sleep` (`mansio_hub`) instead of
  `time.sleep` in a per-agent thread; `mansio_hub_thr` keeps `time.sleep` on a work-thread pool to isolate this factor; (2) dependency
  fetches go through `hub.db` (the bounded DB threads) instead of a per-thread connection; (3) per-claim records are keyed by
  (task id, fence) and written from the hub's `on_claim`/`on_done` callbacks; (4) claim latency is measured around the DB-thread
  claim, so it includes the executor hop. The task set, dependencies, oracle, leases, and runner are unchanged.
  A real agent that blocks a thread on an LLM call would use the sync path (`work_threads`), which keeps threads proportional to busy agents.
- **`indexed_pl` is a research comparator, not a production route.** It uses a file+flock queue and per-process write mutex;
  `tests/test_architecture_boundaries.py::test_production_modules_do_not_import_research_or_fcntl` forbids that in `src/`. It is in the
  tables as the matched baseline only. The hub is the production-viable route (no OS locks, `Mailbox` unchanged) to N>=512 in a
  form that does not need a thread and a connection per agent.

## Shutdown and failure invariants (after review of `215ff38d`)
Every claim returned by a DB thread is handed to one `_run_task` in the same loop step; that coroutine ends in an ACK or a fenced release.
`stop()` (before or during `run()`, optionally `cancel_inflight`) sets events; drains are never cancelled, so a claim in flight is released
(`test_stop_during_inflight_claim_leaves_no_claimed_task`). An ACK in progress is never interrupted. A timeout is decided by waiting on the
work with a deadline, not by exception type (`test_agent_raising_timeouterror_is_acked_as_error_not_released`). Observer hooks cannot affect a claim
(`test_hook_exceptions_never_leak_a_claim`). Each DB thread closes its connection before the pool stops, and connections never exceed `db_threads`
(`test_db_thread_connections_are_closed_and_bounded`). `run()` is single use; `register()` after `run()` is an error (`test_run_is_single_use_stop_before_run_and_register_after_run`).
Per-inbox claims are serial and idle agents rotate (`test_claims_are_serial_per_inbox_and_agents_rotate`, `test_idle_agents_take_turns`).

## Shutdown, third revision (after the third review)
- Shutdown is: set stop; ``asyncio.wait`` on the not-yet-done drains, then on the not-yet-done runs (no ``gather``/``while`` loops: on Python >= 3.12 a ``gather`` over
  finished tasks does not yield, which made the earlier loop spin; `test_stop_right_after_run_starts_never_hangs`, 20 trials, run on 3.11-3.14); then the blocking pool stops run on a worker thread.
- The DB pool is a small dedicated pool (`_DbPool`): each thread closes its own connection when it receives the stop sentinel and then exits, so no thread can take two
  sentinels and no scheduling assumption or barrier is needed (`test_each_db_thread_closes_its_own_connection_deterministically`).
- `KeyboardInterrupt`/`SystemExit` from an agent function: the claim is released (fenced) first, then the exception propagates (`test_system_exit_in_agent_releases_the_claim_then_propagates`).
- Limits (also in the `run()` docstring): an async agent or sync function that never returns keeps `run()` from returning, and an external cancel of `run()` is deferred until cleanup is done and then re-raised.
  Under `cancel_inflight` (and on a task timeout) the claim is **released and the agent's result is discarded**, including when the agent swallows `CancelledError`: the task is redelivered
  (with `task_timeout_s` on every retry), and a sync function's thread keeps running, so its side effects can repeat. An async agent that blocks the event loop defeats `task_timeout_s`.
  After three failed ACK attempts the claim stays claimed until lease expiry. `KeyboardInterrupt`/`SystemExit` in an agent releases that agent's claim, but `asyncio.run` teardown may leave other in-flight
  claims to lease expiry. A sync agent function must not call `db_blocking` after `run()` returned. A plain function that returns an awaitable is awaited (not ACKed as `<coroutine object>`).

## Known limits and follow-ups (source frozen at `eb4b1245`; items below go to a follow-up PR, not this one)
Code items found in review and deliberately not fixed here:
- an observer hook that raises a `BaseException` (not `Exception`) after a claim can leak that claim until lease expiry;
- `_release` is a single attempt: a failed release leaves the claim to lease expiry (no retry), like the 3-attempt ACK that ends in `claimed` until expiry;
- `KeyboardInterrupt` plus `asyncio.run` teardown can leave other in-flight claims to lease expiry.
Behaviour limits (documented in the `run()` docstring): never-returning agents block `run()`; under `cancel_inflight` or on timeout the result is discarded and the task redelivered, and a sync function's thread keeps running (duplicate side effects possible);
an async agent that blocks the loop defeats `task_timeout_s`; `db_blocking` must not be called after `run()` returned.
Documentation mismatches fixed in this text: the scan is scoped (`expired_recipients`), not a global `GROUP BY`; a swallowed `CancelledError` is released, not ACKed.
Evidence limits: see `RESULTS.md` (heads per table; X3 not re-measured on `eb4b1245`; N=512/1024 baselines from an earlier campaign; shard-side record loss at N>=512).
