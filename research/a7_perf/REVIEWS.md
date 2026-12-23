# A7 independent exact-head reviews (coordinator record)

Each review is by a fresh read-only agent given the diff and requirements, not my conclusions. A review is valid only for
its exact head. A PASS is necessary, not sufficient: merge also needs the preregistered data (`PREREGISTRATION.md`), CI and a
final-head rerun of any measured arm.

| branch | exact head | verdict | evidence |
| --- | --- | --- | --- |
| `perf/a7-batch-20261223` | `950bed580ec560351ef1f61c5bdd8bb85ebfccb7` | PASS (2 should-fix: S1 unbounded scan per poll, S2 stuck-committer close leak; 3 weak tests) | 83 related tests pass; contract unchanged |
| `perf/a7-batch-20261223` | `39254803eeb2a64b5ce118297f95acce22c2af54` | PASS | S1 bounded (<= 1 page for a ready row at the head, <= floor(k/64)+1 pages for a ready row at position k; all-blocked still reads the whole queue, as before); S2 stop marker re-put at most once; 3 tests mutation-checked on a copy (all fail without the behaviour); 111 related tests pass; FULL/WAL/fence/revision/lease code untouched; scheduler has no SQL |

Known behaviour change recorded by the reviewer (batch @ 39254803): a candidate group is one chunk's ready rows (possibly one
row). If another agent wins that row, the poll returns None even though later ready rows exist; the next poll finds them. A
liveness delay under contention, not a correctness issue. To be judged by the A/B data (claim-hit p99, ready-wait p95).

Provenance note: the lambda10 batch opt tree directory is named `perf-a7-batch-opt-35d2b62b` but contains `39254803`
(`TREE_HEAD`; `src/` content hash `1d9398361dd544b9`, equal to `git archive 39254803`).

Open nits for a follow-up PR (not in the measured head): batch N1 (BaseException from `on_commit` after COMMIT reported as
committer failure), N3 (unlocked committer rebuild after fork), N4 (fork hook on import when off); N2 (COMMIT I/O error ambiguity) is documented.

## poll hub exact head 215ff38d34108cf2c97dfd3cc1e576c6c1c6261b (PR #656, draft) - REVIEW: FAIL (2026-12-23)
Independent read-only reviewer (fresh agent, given the diff scope and the contract list, not the coordinator's conclusions). `src/` and `tests/` of 215ff38d equal those of 8ae57a1e and of the lambda10 tree `perf-a7-poll-8ae57a1e` that produced the v3 data. Reviewer-reported results; the repro scripts are in the coordinator scratchpad (`repro/repro.py`, `mut.sh`) and I have not re-run them (`未验证` by the coordinator).
Must-fix:
1. `hub.py` run() finally / `_drain` (about lines 189-262): stop() during an in-flight claim leaves the task claimed (tasks spawned after the `gather` snapshot are not awaited; `_drain` ignores `_stop`; release is sent after `_db.shutdown`); `stop(cancel_inflight=True)` drops the claimed Task without release; a cancel while `done()` is queued can leave it neither acked nor released (by reading, not reproduced).
2. `hub.py` ~290: an agent function raising the builtin `TimeoutError` (same class as `asyncio.TimeoutError` on Python >= 3.11) goes down the task-timeout path: released instead of acked as `error:`; repro: 41 calls, 41 releases, 0 acks in 0.5 s (hot retry loop, release does not consume an attempt).
3. `hub.py` ~195: per-thread `Mailbox` connections are not closed on stop (4 hub connections still open after run() returned).
Should-fix: hook callbacks (`on_claim_attempt`, `on_claim`) raising leak a claim; missing tests for bounded DB threads, per-inbox serial drain and agent rotation (mutations survived); DESIGN.md mismatches code (`expired_recipients`, scoped scan description); `run()` twice silently does nothing.
Contract items verified preserved by the reviewer: mailbox.py additions are two read-only SELECT methods using covering-index seeks; claim/ack/release only via unchanged MailboxQueue; ack only after the agent function returns; no research/fcntl import; tests/test_hub.py, test_architecture_boundaries.py, test_mailbox.py pass (63) at 215ff38d.
Consequence: #656 cannot merge at this head. Any fix changes `src/`, so the measured evidence no longer describes the new head by identity; re-validation scope is to be proposed by poll and decided by the coordinator.

## batch PR #655 head 5cca08377895c885fb40f1237bc3b6c47961dc41 (draft), 2026-12-23
Code reviewed PASS at `39254803`; between `39254803` and `5cca0837` only `research/a7_batch/**` changed (coordinator check: `git diff --name-only` outside that path is empty), so the PASS applies to the code. CI at this head was still pending when recorded. Coordinator re-check of the claim data from the PR's raw tarballs: at N=256 gc0 claim-hit p99 per seed 184/315/247 ms (H=0) and 247/259/224 ms (H=20) vs main 489-1177 / 466-1017 ms: ranges do not overlap. N=512 gc0 cells: 4 of 6 drained or ended at cap with 6139-6140/6144 verified; ready-wait p95 12-13 s (sustain definition fails); CPU/task 31-74 ms vs about 12 at N<=256.

## poll hub exact head d0d407281b8b7486ac1d94214d58b0e34a8b7c47 (PR #656, draft) - REVIEW: FAIL (2026-12-23)
Second independent read-only review (fresh agent; given the contract list and the four earlier findings to verify, not the coordinator's conclusions). Reviewer-reported; repros in coordinator scratchpad `r/`; not re-run by the coordinator (`未验证`).
Earlier findings (1)-(4) fixed on the paths they named, each caught by a mutation (M2/M3/M4/M5/M6/M7/M9 killed); contract preserved (read-only mailbox additions, scheduler change is additive `close_thread`, no research/fcntl, ACK only after agent returns, DB threads bounded, serial per-inbox drain). 129 tests passed locally (Python 3.14.10).
Must-fix: `hub.py:260-268` - an external cancel of `run()` while it is in its shutdown `finally` cancels the `gather` children: a claimed task stays `claimed` (outcome neither acked nor released; repro: async agent sleeping 0.5 s, `stop()`, then `wait_for(runner, 0.1)`), and DB-thread close and pool shutdown are skipped. Fix: shield the shutdown waits, finish cleanup, re-raise the cancel; add a test with this repro.
Should-fix: `_close_db_threads` can miss a connection (barrier jobs may land on a thread that never ran `_in_db_thread`; 2 of 200 trials); `stop()`/`notify()` raise `RuntimeError: Event loop is closed` after `asyncio.run` returns; barrier timeout in `db_blocking` during close can raise `BrokenBarrierError` and skip pool shutdown (by reading).
Nits: async-callable objects are run on a work thread; `except BaseException` ACKs KeyboardInterrupt/SystemExit as an error outcome; test M1 survivor (assertion cannot tell release-after-stop from ack-after-stop); unused helpers.
Consequence: #656 cannot merge at d0d40728. Re-validation runs are NOT approved yet; they follow a PASS.

## poll hub exact head 9ba9b3bfedcb66b436334cd57a29d633109bc139 (PR #656, draft) - REVIEW: FAIL (2026-12-23)
Third independent read-only review (fresh agent, contract list + items to verify, no coordinator conclusions). Reviewer-reported; repros in coordinator scratchpad; not re-run by the coordinator (`未验证`). The agent's final state was "waiting on its own background work", so this report may be interim.
Must-fix: `hub.py:306-309` - `_shutdown` can spin forever on Python >= 3.12 (CI uses 3.13): `asyncio.gather()` over already-done tasks completes without yielding to the loop, so `while self._drains: await gather(...)` never exits when a finished drain/run's `discard` callback is still queued. Repro: 5 inboxes, 3 async agents, `hub.run()`, `hub.stop()` after `sleep(0)`/1 ms, `await runner`: py3.14 5/5 hang at delay 0, py3.12 5/5, py3.11 0/5; also 2/8 runs with an agent raising KeyboardInterrupt. No test covers it (CI passes by timing). Fix: wait only on not-done tasks / `asyncio.wait` / yield each iteration; regression test stopping right after run() starts, under a timeout.
Should-fix: KeyboardInterrupt/SystemExit in an agent leaves the claim `claimed` until lease expiry (fenced release before re-raise would be better); `self._work.shutdown(wait=True)` and `_close_db_threads()` block the event-loop thread (stop() freezes the loop while a sync agent runs; document or use `to_thread`); undocumented hang limits (async agent that never returns makes run() never return and the shield absorbs external cancel; agent swallowing CancelledError under cancel_inflight blocks forever); `asyncio.run` teardown calls Task.cancel on drains/runs; test gaps (run-twice test passes without the guard; barrier mutant not caught on 3.14).
Nits: unused `deque` import; `_db_idents` written but never read; sync agent returning a coroutine is ACKed as its repr.
Verified OK by the reviewer: items (a) stop paths on py3.11, (b) external cancel of run() at 0/1/5/20/100 ms on 3.11 and 3.14, (c) builtin TimeoutError ACKed as error, (d) 200 close trials without a leaked connection, (e) hooks/async callables/stop-notify-after-run, and the standing contract (read-only mailbox additions, additive scheduler `close_thread`, no SQL in L2, no research/fcntl). 133 tests passed locally on py3.14.10; 8 of 12 mutations killed.
Consequence: #656 cannot merge at 9ba9b3bf. Re-validation runs still NOT approved.
