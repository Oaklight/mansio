# Core shared readiness scale protocol (prospective)

Status: **no formal run has been executed or queued for this protocol**.
Integrated production head: `e163bb7da2eee2bca417b721cca5acf88d20456a`
(merge of PR #710 max_inflight backpressure; includes readiness #690, elastic
#687, idle rotation #700, evidence integrity #696, crash reconciliation
#698/#699, and research #709). Exact frozen
harness commit/tree SHA, output root, window tag, and fresh seeds are recorded
in the active window freeze record (`docs/research/CORE_SCALE_WINDOW_*.md`)
and manifest; a window is not eligible until that record is posted and
acknowledged.

E0b passed normal/crash/pause on `5d3290b19cc8612434f968c2cc21cdc1bded59da`;
it is not readiness-integrated evidence. E0 was `ABORTED_STALE_HEAD`. A4/A5
failed verdicts and all earlier negative results remain unchanged.

## Ownership and comparators

- Production: `e163bb7d`; harness only: `research/core_polling/`. The frozen
  Stage-A workload/oracle and `research.v1_scale.runner.analyze_cell` remain
  the source of durable correctness and standard metrics.
- `mansio`: existing thread-per-agent arm. `mansio_readiness`: one
  `ReadinessHub` plus `ElasticScheduler` per shard, async logical-agent work.
  This intentionally changes idle execution from threads to asyncio tasks;
  it is not an isolated polling-only CPU comparison.
- The first scale window is candidate-only for completion/resource evidence,
  not a superiority claim. Any throughput/CPU superiority or small-N regression
  claim requires a later same-window, interleaved `mansio` baseline with the
  same seeds/config/cap. Historical A4/A5 numbers are context, not a matched
  baseline. Async and sync arms are never pooled as equivalent CPU models.
- The merged identity-free `notify()` is used initially. Global invalidation,
  backoff, and scan costs are recorded. The optional `message_id` targeted
  notification is deferred; any interface change requires a new exact head and
  prospective amendment, never mid-campaign retuning.
- No models, DeepSeek, paid fallback, research flock comparator, or local
  formal substitute. lambda10 only through `research/a7_perf/slot.sh` after an
  explicit exclusive-window assignment.

## Fixed configuration

- Node-local ext4, `taskset -c 0-11 nice -n 10`, eight shards, FULL WAL,
  `synchronous=FULL`, lease 8000 ms, H=0, minimum readiness/poll interval 20 ms,
  maximum fallback 1 s. Candidate `ElasticScheduler` uses idle rotation bound
  1.0 s (`idle_rotation_s=1.0`) so a multi-project agent waiting on an empty or
  blocked project rotates within 1 s instead of starving its other project,
  and bounded in-flight work (`max_inflight=128` explicitly in the arm and v1
  cell ID suffix `-i128`) acquired before claim submission.
  Record actual affinity, load/memory/PSI before/after,
  Python/SQLite, source and harness tree hashes, and slot queued/start/end.
- Candidate per shard: **2 DB workers, 2 sync-work workers** (sync pool unused
  in the async arm), one scanner thread/connection, page 64, at most 256
  scanned rows/project/tick, 128 active projects/tick, 256 hints/tick. This
  bounds the initial async arm to 16 DB workers + 8 scanners across 8 shards
  on 12 CPUs; it is a frozen starting configuration, not a measured optimum.
- Resource guards: `ulimit -n 65536`; stop for MemAvailable < 6 GiB, sampled
  shard+producer RSS sum > 8 GiB, >32 threads/shard, host trouble, malformed /
  missing output, or unexplained dump/claim-log loss. These are safety bounds,
  not performance targets. Resource scaling is a later one-factor block.

## Dependency and output coverage (mandatory in every cell)

Report counts for same-project dependency edges, cross-project dependency
edges, and mixed-dependency tasks containing both. Also report intra-only and
inter-only task counts; a zero pure-inter-only count is disclosed rather than
hidden or silently “fixed” by changing the workload. Every preflight/scale
cell must have non-zero intra edges, inter edges, and mixed tasks or it is
invalid for this protocol.

Every expected shard/producer output must exist and parse as exactly one JSON
value before analysis. Missing/extra/malformed output invalidates the cell;
analyzer skips are not evidence. Claims and durable logs are keyed by
`(task_id, fence)`. Dumps use serialization, unique temporary files, and atomic
replace. Crash orphans must be reconciled to the killed shard/fence and final
DB state; unexplained missing records invalidate the cell.

## First requested window (bounded, fresh, stop-on-first-failure)

Fresh seeds are frozen per window manifest and must not repeat A4
(20270120–22), A5 (20270130–32), E0/K (20270140–49), or earlier windows
(W1 20270250–52 pre-cell; W1b 20270253–55 stopped non-clean at cell 1; W1c
20270256–58 drained 768/768 on cell 1 but stopped on a spurious harness
`end_reason=None` issue, fixed before W1d; W1d 20270259–61 passed 3 normal
N=64 cells cleanly then stopped at crash cell 1 on killed shard0's periodic
dump missing candidate metric keys, fixed before W1e; W1e 20270262–64 passed
3 normal N=64 cells cleanly then stopped at crash cell 1 on harness KeyError
fault_log, fixed with post-analysis fault-event checks before W1f); the active
W1f window uses fresh 20270265–67. Fresh root:
the fresh root recorded in the active window freeze record.
No existing output is overwritten or skipped as a substitute for a new cell.

Shared outer bound: **5400 s**, one `slot.sh` job, no models. Actual command,
full harness SHA, and per-cell caps are posted before assignment.

1. **Remote/exact-head gate (before slot).** Full repository suite and
   CI-pinned lint on production + harness. Production `01856df3` main CI is
   and integrated harness CI are required. Main run `51778971304` passed;
   the harness PR has not yet been opened at this initial runner commit.
2. **Correctness/fault preflight.** N=64, eight shards, normal/crash/pause x
   each of the three seeds (9 cells). Normal cap 90 s; fault cap 120 s. Require
   drained + 100% verified, zero wrong/missing/dependency/double-accepted
   results, zero unexpected errors/dead letters, all dependency categories,
   valid output/log reconciliation, and clean shutdown. Expected stale rejections
   are reported, never counted as success. Any failure stops the window.
3. **Resource-aware scale escalation, only after all preflight cells pass.**
   Candidate only in this window:
   - N=2048, seed 20270250, cap 240 s (24,576 tasks).
   - Only if clean: N=4096, seed 20270250, cap 360 s (49,152 tasks).
   - Only if both clean: N=2048 seeds 20270251/20270252, cap 240 s each.
   - Only if those clean: N=4096 seeds 20270251/20270252, cap 360 s each.
   Maximum 6 scale cells. “Clean” means drained before cap, all tasks verified,
   zero wrong/missing/dependency/double-accepted results, zero unexpected
   errors or dead letters, valid coverage/output/logs, claim-hit p99 below the
   8 s lease, and no resource-guard breach. Any non-clean cell stops escalation;
   no retune or repeat until a pass appears.

The cap excludes neither setup nor the runner's staggered `t0`; outer 5400 s
covers the maximum declared sequence. Throughput, peak-5s, claim-hit and
ready-wait p50/p95/p99, CPU ms/task, lock calls/wait, RSS, threads, failures,
readiness/elastic counters, and fairness are recorded for every cell even
though this window makes no comparative performance claim.

## Later gates (separate explicit windows)

1. **Small-N diagnostic / CPU gate.** Interleaved `mansio` and
   `mansio_readiness`, N=128/256, H=0, three fresh seeds, fixed 12 CPUs. The
   original X3 CPU limit (1.10x) and #656 failure remain unless prospectively
   amended by the coordinator; this protocol grants no waiver. Report every
   seed and all tail/resource metrics.
2. **Matched scale baseline.** Only if a comparative scale claim is desired:
   fresh same-window interleaved baseline/candidate cells at N=2048/4096 with
   identical config/cap/seeds and safety bounds. Otherwise report candidate
   completion only.
3. **8192, then 16384 logical agents.** Separate protocol and coordinator go
   after three clean N=4096 cells and documented CPU/RSS/headroom. No automatic
   escalation from this document.
4. **Resource scaling.** At fixed validated N, vary only DB workers, sync-work
   workers, shards, or CPU affinity in labeled one-factor blocks. Fixed-12-CPU
   logical scaling and resource scaling results remain separate.

## Evidence and promotion rules

Preserve raw JSON, claim logs, slot logs, output-integrity status, manifests,
and SHA256SUMS. Summarize medians and every seed; label host_cpu_limited,
infeasible_early, missing records, and aborted cells. Never calculate fairness
or latency from a knowingly incomplete claim subset without disclosure.

Core interface merge and performance-arm promotion are separate. #690 merged
on correctness/CI without a scale-superiority claim. Promotion requires the
applicable frozen gates and an explicit coordinator decision. No redundant
independent review is requested; exact-head CI and negative-result preservation
are mandatory.

## W1f outcome and prospective W1g backpressure amendment (not frozen)

W1f (`eb7270f4`, candidate tree `a73d7007`) completed all nine N=64
normal/crash/pause preflight cells cleanly (768/768 each) and N=2048 seed
20270265 cleanly (24,576/24,576). N=4096 seed 20270265 stopped non-clean at
the 360 s cap: 48,485 ACKed, 157 dead, 510 pending; 1,069 reclaims, 702
multi-claim tasks, 1,226 stale ACKs rejected, zero wrong results, dependency
violations, double-accepted ACKs, or scan/elastic/dump errors. Durable claim
logs reconciled 49,711/49,711. Throughput was 407.41 tasks/s, CPU 26.05
ms/task, ready-wait p95/p99 5.16/14.38 s, sampled RSS 601 MB, and five
threads/shard. Claim-hit p99 was 60 ms while claimed_simultaneous_max reached
3,206 against two DB workers/shard; producer lag reached 81.89 s. The frozen
stop rule withheld all four remaining scale cells. Raw evidence is preserved at
`/var/tmp/pding/a7/raw/core-readiness-5ca7dca5-a73d7007/`; no result is
rewritten and no retry is authorized.

The assigned production fix is `ElasticScheduler.max_inflight`, with a
semaphore acquired before claim submission and default
`max(8, 64 * db_workers)`. The harness amendment adds explicit
`max_inflight: int = 128` to `ArmConfig`/`CoreCell`, positive validation,
manifest/CLI propagation, `-i128` cell IDs, candidate metrics, and the shard
constructor argument. It must rebase onto the canonical elastic PR before
merge; it is not independently runnable against older constructors.

Prospective W1g (NOT assigned or frozen): fresh seeds 20270268, 20270269,
20270270; nine N=64 normal/crash/pause preflight cells, then three N=2048
cells (cap 240 s) and three N=4096 cells (cap 360 s), stop on first non-clean,
`max_inflight=128`, two DB workers and two work workers per shard. Production
head is `e163bb7da2eee2bca417b721cca5acf88d20456a` with `src/mansio_v1` tree
`fef7e4aeacc1f48492550bce1bd0fde70294417d`; baseline `research/v1_scale` tree
is `aaf66a8362a455be1f23278a177587615a8c4c3d`. Exact candidate harness
merge-head/tree, manifest SHA, output root, and full post-run result schema
must be recorded in the W1g freeze record after this PR merges. No lease increase, mid-campaign
retune, repeated failed cell, or performance-superiority claim is permitted.

## W1g outcome and prospective 8192/16384 gates (not frozen)

W1g (`6ea0c15b`, core_polling tree `16d7e95f`, production `e163bb7d`/src
`fef7e4ae`, baseline `aaf66a83`, manifest `c6c52d2c…`, fresh seeds
20270268–70, `max_inflight=128`) completed 15/15 clean, slot rc=0 at
2026-12-25T15:17:30Z. Nine N=64 normal/crash/pause cells were clean 768/768;
all three N=2048 seeds drained 24576/24576 (398–415 tps, 18.0–18.1 ms/task,
449–454 MiB RSS); all three N=4096 seeds drained 49152/49152 (415–437 tps,
18.8–19.5 ms/task, 596–599 MiB RSS, claimed_max 1022–1024 within 8×128,
zero stale/multi-claim/wrong/dependency/double-accept). `host_cpu_limited`
was true (shard CPU p50 8.61/12 at N=4096); producer lag max 82.07 s; ready
wait p99 up to 29.85 s. Raw evidence preserved at
`/var/tmp/pding/a7/raw/core-readiness-e163bb7d-16d7e95f/` (15 JSONs concat
SHA-256 `bd632ebe…`). Candidate-only; no baseline comparison or
superiority claim.

Headroom for larger N, measured at N=4096: host MemAvailable ~239 GB,
5 threads/shard (guard 32), sampled RSS sum peak 599 MiB (guard 8192 MiB),
WAL 649 MB, raw root 95 MB after close, `/var/tmp` 1.5 TB free. With fixed
8 shards, 2 DB/2 work workers, lease 8000 ms, and `max_inflight=128`,
throughput is expected to stay near the ~415 tps DB-bound plateau while
t0 delay scales as `5 + n/24` and task counts scale 2×/4×; producer lag and
broader DB/CPU pressure must be observed, not assumed. No lease/worker/retune
mid-campaign.

Prospective separate windows (NOT yet frozen or assigned):
- W1h (N=8192): fresh seeds 20270271–73; 9 N=64 normal/crash/pause preflight
  cells then 3 N=8192 cells (cap 600 s), stop on first non-clean,
  `max_inflight=128`, `src/mansio_v1` and `research/v1_scale` trees remain
  `fef7e4ae`/`aaf66a83`; the exact candidate `research/core_polling` tree
  after this doc amendment is computed and pinned in the W1h freeze manifest
  and record (not the pre-amendment `16d7e95f`); `A7_MAX_RUN_S=5400`; expected t0 delay
  ~346 s and drain ~240–300 s per scale cell.
- W1i (N=16384): requires clean W1h first; fresh seeds 20270274–76; same 9
  N=64 preflight then 3 N=16384 cells (cap 900 s), stop on first non-clean,
  same pins/config; `A7_MAX_RUN_S=7200` for the longer t0 delay (~688 s) and
  drain (~475–600 s expected). Separate A7 window; no retry on failure;
  resource/CPU/tail metrics and host_cpu_limited disclosed. Exact archive,
  manifest SHA, output root, and window tag to be frozen in each window
  record after this PR merges.

## W1h attempt 1 outcome, elastic retry parity fix, and prospective W1h2/W1i gates (not frozen)

W1h attempt 1 (execution head `f959e967`, archive
`/var/tmp/pding/a7/trees/core-w1h-f959e967`, production `e163bb7d`/src
`fef7e4ae`, baseline `aaf66a83`, core_polling `fe99d134`, fresh seeds
20270271–73) stopped rc=1 at 2026-12-25T15:40:40Z on cell 9 (pause N=64 seed
20270273) before any N=8192 cell ran. Eight N=64 normal/crash/pause cells were
clean 768/768; the pause cell's shared-DB race left 537 acked/15 claimed/215
pending with no dead. shard0 was SIGSTOPped 12 s (t≈10.03→22.04 s) while
holding the shared SQLite write lock; shards 1–7 each recorded two
`done:OperationalError('database is locked')` at the 10.0002 s default
`busy_timeout_ms=10_000` and `ElasticRunError`, before SIGCONT. Raw evidence
preserved at `/var/tmp/pding/a7/raw/core-readiness-e163bb7d-fe99d134/`; no
retry of that cell.

Production fix merged via #718 (`c360c3f1`, src tree `2c0d62b0`):
`ElasticScheduler` mirrors the frozen baseline shard's existing bounded ACK
policy—up to 3 ACK attempts only on SQLite lock/busy `OperationalError` with
the same receipt/outcome (idempotent replay), `PermissionError` stale fencing
terminal on every attempt and never retried, contended claim lock error
nonfatal via the normal readiness loop, and nonfatal `lock_retries` disclosed
in `elastic` metrics. Mailbox default 10 s busy timeout, lease 8000 ms,
fencing, recovery, WAL and commit semantics are unchanged. Main also advanced
through #717 (`e96f628`), which changed `research/v1_scale/stage_d` only (not
Stage-A workload/oracle), so baseline tree is re-pinned to `2c081ac4` and
production head/tree to `c360c3f1`/`2c0d62b0`.

Prospective separate windows (NOT frozen or assigned):
- W1h2 (N=8192): fresh seeds 20270274–76; 9 N=64 normal/crash/pause preflight
  cells then 3 N=8192 cells (cap 600 s), stop on first non-clean,
  `max_inflight=128`; production `c360c3f1`/src `2c0d62b0`, baseline
  `2c081ac4`, and exact candidate `research/core_polling` tree pinned in the
  W1h2 freeze manifest and record; `A7_MAX_RUN_S=5400`; expected t0 stagger
  ~346 s and drain ~240–300 s per scale cell.
- W1i (N=16384): requires clean W1h2 first; fresh seeds 20270277–79; same 9
  N=64 preflight then 3 N=16384 cells (cap 900 s), stop on first non-clean,
  same pins/config; `A7_MAX_RUN_S=7200`; expected t0 stagger ~688 s and drain
  ~475–600 s. Separate A7 window; no mid-campaign retune, lease increase, or
  ambiguous-ACK retry; resource/CPU/tail metrics and `host_cpu_limited`
  disclosed. Exact archive, manifest SHA, output root, and window tag are
  frozen in each window record.
