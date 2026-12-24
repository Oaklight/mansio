# v3-on-main validation protocol (frozen before data, 2026-12-23)

Status: prospective under amendment A3 of `PREREGISTRATION.md`. All runs on lambda10 only, one at a time, through `slot.sh` (a7.lock then the gateway disk.lock). No model calls, no paid budget. Completed cells of earlier heads are not rerun.

## Arms and provenance
- `main` = tree of main `70d87804` (includes #657 `claim_first_of`, #660).
- `v3` = tree of the exact reviewed head of branch `perf/a7-wlock-v3-main-20261223` (SHA recorded in TREE_HEAD). Each tree is a `git archive` of its commit; `src` hash recorded; the runner uses each tree's own `src` (runner resets PYTHONPATH to its own tree).
- Harness identical in both trees (`git diff main..v3 -- research/v1_scale` must be empty).

## Matched interleaved A/B (`ab_driver.py`, arms interleaved per cell, fixed order seed)
| Block | N | H (hist/agent) | seeds | cells |
|---|---|---|---|---|
| lowN-128 | 128 | 0, 20 | 20270104-09 (two sets: s1 04-06, s2 07-09) | 24 |
| lowN-256 | 256 | 0, 20 | 20270104-09 | 24 |
| scale-512 | 512 | 0, 20 | 20270101-03 | 12 |
| scale-1024 | 1024 | 0, 20 | 20270101-03 | 12 |
Each block is a separate slot job (<= 3600 s); `ab_driver.py` is resumable, a finished cell is never repeated.

## Fault block (X1), v3 arm only, N=128 H=0
crash and pause, seeds 20270110-12 (6 cells): `research.v1_scale.runner cell --system mansio --n 128 --seed S --fault {crash,pause}` on the v3 tree. Pass = all rows verified, 0 dependency violations, 0 double accepted acks, recovery completes.

## Metrics and decision
- X1: 0 wrong results, 0 dependency violations, 0 double acks, 0 missing rows in all A/B cells; fault block passes.
- X4: independent exact-head review confirms synchronous=FULL, WAL, fence/lease/ACK unchanged, no OS locks in `src/mansio_v1`.
- X2 (primary): v3 sustains strictly more (N,H) combinations at N=512/1024 than main (sustain = drains before cap, 100% verified, ready-wait p95 <= 4 s), or, at the largest N where both sustain, claim-hit p99 >= 25% lower with ready-wait p95 not >10% worse and CPU/task not >10% worse.
- X3 (disclosed, not a veto): at N=128/256, H=0 and 20: peak-5s, claim-hit p99, CPU/task, ready-wait p95 ratios v3/main, pooled and per seed set, with per-seed ranges. Mode rule per A3.
- Merge only if X1, X4 and X2 hold. A3 does not allow any other relaxation. Report negatives as they are.
- Not claimed: general superiority; exactly-once; behaviour for writers in other processes (they still contend in SQLite).

## Known interaction
PR #658 (group commit, draft) calls `_begin_immediate` in its committer without releasing the gate on COMMIT/ROLLBACK; it must release in a `finally` before it can ever be stacked on v3 (batch review). #658 stays unmerged.

## After integration: logical 2048/4096 scale (owner-approved, free, no model calls) - A4, to be frozen separately
Single-cell preflight (1 seed, cap 150 s, 8 shard processes) at N=2048 then 4096 on the merged main, same harness and metrics, bounded by `ulimit -n`, the cap and slot limits; 3 seeds only if the preflight drains cleanly. Protocol document to be committed and frozen before those runs.

## Known limits of the gate (from independent review of c66744b3, reviewer-reported)
- Not async-exception safe at every bytecode boundary: an asynchronous exception delivered at certain points (for example on entry to `_PathGate.release`, or between `acquire` returning and `_gate_held = True`) can leave the gate held until all Mailbox objects for that path are garbage-collected. The same injection storm also leaks open SQLite transactions on main (72-164 per run on main, 212-351 on the branch), so this is not a new kind of fragility, but the recovery differs. The real `Mailbox.enqueue` path showed 0 wedges in 16 runs of ~6-8k async exceptions.
- Not re-entrant: a nested write transaction on the same Mailbox waits `busy_timeout_ms`, then fails with `database is locked` (documented, tested).
- Fork: a child that inherits a stale `_gate_held=True` from a holder that forked mid-transaction can create two owners (contrived; sharing an SQLite connection across fork is unsupported).
- `busy_timeout_ms` larger than `threading.TIMEOUT_MAX` raises `OverflowError` when contended.
