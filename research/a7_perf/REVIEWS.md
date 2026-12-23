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
