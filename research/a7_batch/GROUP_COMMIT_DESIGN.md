# Group commit design note (A7 batch, optional, default off)

Code: `src/mansio_v1/groupcommit.py`, `Mailbox.apply_batch` and `op_*` builders in `mailbox.py`.
Scope: `MailboxQueue(group_commit=GroupCommitConfig(...))` routes `claim_first_of`, `ack`, `renew` through one
committer thread per `MailboxQueue`. Nothing else changes; `synchronous=FULL` and WAL are untouched.

## Mechanism
Callers (threads) build an operation (arguments validated in the caller thread) and block on a future. The committer
thread collects operations until `max_batch` or `window_ms` after the first (`window_ms=0`: only operations already
queued, no added delay), then runs `BEGIN IMMEDIATE`; each op under its own `SAVEPOINT`; one `COMMIT`; then resolves futures.

## The four validity requirements
1. **No early ACK.** A future is resolved only after `COMMIT` returned success. Under `synchronous=FULL` that is after the
   WAL fsync. `on_commit` callbacks (notifications) also run only after `COMMIT`, only for ops that succeeded, and a
   callback exception cannot change any result.
   Tests: `test_batch_shares_one_commit_and_results_are_durable`, `test_on_commit_runs_after_commit_only_for_successes`
   (the callback reads the row from a second connection and must already see `acked`).
2. **Per-operation atomicity and isolation.** Each op is `SAVEPOINT` / `RELEASE`; an exception does `ROLLBACK TO` +
   `RELEASE` for that op only (an ack and its successor inserts are one op, so they stay atomic). The failed op's future gets
   its own exception (`StaleFence`, `IdConflict`, ...); other ops still commit.
   Tests: `test_stale_fence_fails_only_that_op`, `test_ack_successors_atomic_and_conflict_isolated`.
3. **Checks inside the shared transaction.** Owner, fence, revision and live-lease checks are the same `_require_live_claim`
   / `_renew_in_tx` / `_ack_in_tx` code the single-op methods use, executed after `BEGIN IMMEDIATE` (write lock held) with
   the clock read at execution, before `COMMIT`. No other writer can interleave between a check and the commit of the same
   transaction. A lease that expires while an op waits for its batch fails the op (`StaleFence`): the safe direction,
   bounded by `window_ms`. Test: `test_lease_expiry_is_evaluated_at_execution_time`.
4. **Crash mid-group.** Nothing is acknowledged before `COMMIT`; a process death before `COMMIT` leaves SQLite to roll
   back the uncommitted WAL transaction, so every claim is still `claimed` and recovers by lease expiry; the old receipt stays
   fenced. A failed `BEGIN`/`COMMIT` (or injected pre-commit failure) fails every op in the batch and notifies nobody.
   Tests: `test_crash_before_commit_leaves_claims_recoverable` (subprocess `os._exit(17)` before COMMIT, then recovery and
   fencing checked), `test_commit_failure_rolls_back_everything_and_notifies_nobody`.

## Committer failure modes (bounded failure, no hang)
- **Caller wait is bounded**: `busy_timeout + window + margin` (default margin 1 s). On timeout the caller gets
  `MailboxError`: "operation not applied" if the op never started (its future is cancelled and the committer skips it), or
  "outcome unknown" if its batch was already executing (it may still commit; replaying an ACK is idempotent).
  Test: `test_stuck_committer_times_out_and_unstarted_ops_are_never_applied`.
- **Committer thread dies** (`BaseException` anywhere in collect/commit): the batch's callers get `MailboxError`, the
  transaction is rolled back, the committer marks itself closed and fails everything still queued; later calls fail at once.
  Test: `test_dead_committer_fails_the_batch_and_every_later_call`.
- **`close()`** commits operations already queued (FIFO before the stop marker), then stops; whatever cannot finish within the
  bounded join is failed explicitly; later calls raise. Test: `test_close_commits_queued_ops_then_rejects`.
- **fork**: an `os.register_at_fork` child hook marks inherited committers dead (their thread does not exist in the child) so
  calls raise immediately; `MailboxQueue` notices the pid change and starts its own committer.
  Test: `test_forked_child_fails_fast_and_queue_rebuilds_its_committer`.

## Known limits (not hidden)
- If `COMMIT` itself raises after SQLite wrote the frames (I/O error), callers get an error although the transaction may be
  durable. That ambiguity is the same as the plain path; ACK replay by the same claim is idempotent.
- One committer thread per process (`MailboxQueue`): it serializes the process's writes (which also removes in-process
  write-lock retries, a confound for the A/B against the writelock branch). Cross-process contention is unchanged.
- Added latency per op is at most `window_ms` plus the batch's execution time; no fairness guarantee beyond FIFO queueing.
