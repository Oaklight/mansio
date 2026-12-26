# Core matched resource/tail/fault scaling W2 — prospective review proposal

Status: **prospective post-#756 W2 amendment (three W2 proposal documents plus one disclosed one-line Core runner baseline re-pin); not frozen, not assigned, and no cell has been run or queued**. PR #755 merged the baseline re-pin and opt-in paired execution with green verify/GitGuardian. This amendment updates only W2 proposal artifacts; it does not rewrite A4/A5, W1, W1j, or N3. No launch is authorized. Coordinator/coord-science review, an explicit retry-asymmetry accept-or-fix decision, actual-freeze seed/root rechecks, exact archived-head verification, and an explicit exclusive lambda10 A7 assignment are still required.

## Purpose and non-duplication

W1g/W1h2/W1i established candidate-only completion at N=2048/4096/8192/16384. They did not provide matched current-head baseline resource, tail, or scale-fault evidence. W2 therefore proposes adjacent `mansio`/`mansio_readiness` pairs at N=2048 and N=4096 only, with fixed 12 CPUs and the same seed/workload/cap within each pair. It does **not** repeat W1g/W1h2/W1i, reopen N3, fit a cost model, retune a failed cell, or claim an isolated polling-only effect.

The candidate changes both shared readiness and elastic asynchronous execution. The legacy baseline is thread-per-agent and unbounded in flight. Results are a declared system-level comparison, not equal-resource or equal-inflight controls and not general superiority.

## Preserved history (unchanged)

- [A4 protocol/results](../../research/a7_perf/SCALE_2048_4096_PROTOCOL.md) / [results](../../research/a7_perf/SCALE_2048_4096_RESULTS.md): original N=2048 preflight failed at cap: 23,804 ACKed / 469 dead / 303 pending, 2,698 `OperationalError`s, claim-hit p99 10.1 s, ready-wait p95 4.62 s, 111 ms CPU/task, 251 threads/shard, 1,603 simultaneous claims, load about 110, RSS about 1.5 GiB. N=4096 and extra seeds were not run. A4 is not rerun or retuned.
- [A5 protocol/results](../../research/a7_perf/SCALE_A5_PROTOCOL.md) / [results](../../research/a7_perf/SCALE_A5_RESULTS.md): scaled-poll N=4096 failed at cap with 48,164/49,152 verified, 298 dead, 690 pending, claim-hit p99 9.59 s, 72.3 ms CPU/task, 9,982,224 polls, 514 threads/shard, load 113.64, RSS 2.45 GiB. This is historical context, not W2's comparator.
- [W1f](CORE_SCALE_WINDOW_W1F_20261225.md): candidate N=4096 failed with 48,485 ACKed / 157 dead / 510 pending, 1,226 stale ACKs, 702 multi-claim tasks, 1,069 reclaims, and `claimed_max=3206`. The subsequent bounded W1g result does not erase this failure.
- [W1g](CORE_SCALE_WINDOW_W1G_20261225.md), [W1h2](CORE_SCALE_WINDOW_W1H2_20261225.md), [W1i](CORE_SCALE_WINDOW_W1I_20261225.md): clean candidate-only scale evidence, including N=2048/4096/8192/16384 completion. No matched baseline, resource superiority, or promotion claim is imported from them.
- [W1j](CORE_SCALE_WINDOW_W1J_20261225.md): all 12 cells correctness-clean but the predeclared 1.10× CPU/task gate **FAILED**: median ratios 1.9784925 at N=128 and 2.6877161 at N=256. That verdict remains failed. Under the prospective owner A3 policy, W2 measures/discloses X3 rather than retroactively converting it to a PASS or silently making it a new veto.
- [N3A outcome](N3_OUTCOME_20261225.md): 48/72 clean plus cell 49 `harness_error` for missing `producer.out.json`; partial DB 279 ACKed / 9 claimed / 3,423 pending, 5,749 claim errors, and 6,814 lock calls totaling 61,458.4663 s. It stopped at the 60 s early-stop heuristic, not the 900 s cap; it is incomplete evidence, not universal N=1024 infeasibility.
- [N3B outcome](N3B_OUTCOME_20261225.md): 24/24 clean execution but `cost_model_passed=false`; total max APE 70.675566%, Spearman 0.760870, and dispatch/dependency/recovery component failures. N3C/D were not run. N3 is closed: no retry, retune, further formal window under that protocol, or H_N3.1 claim.

The original preregistration and A3 policy are in [PREREGISTRATION.md](../../research/a7_perf/PREREGISTRATION.md). A3 is prospective: X1 correctness/fault recovery and X4 durability are mandatory; X2 scale is primary; X3 is measured and disclosed, not a merge veto. No previous failed X3 verdict is edited.

## Review-base identity and resolved harness prerequisites

Verified from post-#756 `origin/main` before branching:

| item | exact value |
|---|---|
| Review base / merged #756 head | `9e33f913e0794ad6aa571c34dba0b6fbebccd9c5` |
| Review-base root tree | `9c06deaea74802e4f40878e29ecf2995916435db` |
| Production integration head | `2816290b82903cfd32aa70fa558e8bc636d245c8` |
| `src/mansio_v1` tree | `9a42e2171f8ddb2210fe74b96d6255a4355b830d` |
| `research/v1_scale` tree | `6505a5b9d9a26616c1d6d5c3a805515a254279b3` |
| `research/core_polling` tree | `c17dae3fa9431a6fd52bce3bcf5b6a26467dc305` |
| Proposed execution head | **pending reviewed freeze merge head; not this amendment branch head** |

#755 merged with green verify/GitGuardian and resolved the first two proposal blockers: `BASELINE_HARNESS_TREE` now equals `0e9102a3…`, and optional manifest `execution_mode="paired_blocks"` implements the reviewed adjacent-pair behavior. `PRODUCTION_HEAD` and production source are unchanged and ancestral. The one-line Core runner re-pin changes the candidate tree from `fecdc0db…` to the exact value tabled above; the output root uses that recomputed tree. The execution head remains the future reviewed freeze merge head, not review base `9e33f913`, because this amendment changes the archived bytes. Default `stop_on_first_nonclean` behavior and the original `_load_manifest()` return shape remain unchanged for existing manifests. Historical pins are not edited.

From old baseline `b867f9c0…` to `0e9102a3…`, only SnugPy files/tests changed; Stage-A `runner.py`, `shard.py`, `queues.py`, and `workload.py` are unchanged. From W1j baseline `2c081ac4…` to current, `Cell` gained N3 resource fields and parent CPU is now included in analysis output. W2 is new current-head evidence, not a continuation of W1j.

**Remaining pre-launch decision/disclosure:** legacy/threaded paths retry broad `sqlite3.OperationalError`, while production `ElasticScheduler` retries only lock/busy errors. This amendment makes no retry change. Coord-science/owner must explicitly accept that asymmetry for this system-level comparison or request a separate minimal parity PR before freeze. Final CI, exact-head archive verification, and A7 assignment also remain required; no archive is created by this PR.

## Comparator and resource semantics

Common to both arms: Stage-A workload/oracle, H=0, uniform arrival, 8 shards, 3 jobs/agent × 4 stages, mean work 2.0 s, arrival window 20 s, `poll_s=0.02`, lease 8000 ms, Mailbox busy timeout 10000 ms, `MANSIO_V1_LOCAL_WRITE_ADMISSION=1`, FULL WAL and `synchronous=FULL`. Candidate adds one `ReadinessHub` plus `ElasticScheduler` per shard, 2 DB workers and 2 work workers per shard, readiness min/max interval 0.02/1.0 s, idle rotation 1.0 s, and `max_inflight=128`.

`max_inflight=128` is **per shard**, acquired before durable claim and held through dependency reads/execution/ACK/release. Eight shards permit a global upper bound of **1024**, not 128. Legacy non-N3 `mansio` uses `BaseCell` and `research.v1_scale.shard` and has no `max_inflight` enforcement. N3 `threaded_shard` has a per-process semaphore; it is not the legacy baseline path. W2 deliberately uses legacy `mansio` versus production `mansio_readiness`, declares the asymmetry, and does not claim equal inflight controls or isolate readiness from elastic execution. No resource sweep or extra-core comparison is bundled into W2.

#753 makes threaded `StaleAck` terminal/not an error and retries `sqlite3.OperationalError` up to three times; other exceptions are terminal. Frozen legacy base has the same broad `OperationalError` retry shape. Production `ElasticScheduler`, however, retries only lock/busy `OperationalError`, treats stale `PermissionError` as terminal, and records `lock_retries`. Thus the production candidate and legacy/threaded comparators are not claimed to have byte-identical retry policy. Any further parity change requires its own reviewed code/test PR and new tree pins before freeze.

## Proposed manifest, split, cells, and caps

- Manifest: `docs/research/CORE_MATCHED_RESOURCE_W2_MANIFEST_20261226.json`.
- Split: `docs/research/CORE_MATCHED_RESOURCE_W2_SPLIT_20261226.json`.
- Proposed fresh seeds: **20270500–20270507**, all used exactly once per relevant pair. At 2026-12-26T06:50:01Z, current-main/history checks outside these W2 files, GitHub issue/PR searches, and checked lambda10 raw/tree paths found no collisions. This is not an actual-freeze certificate: repeat all checks immediately before freeze. Replace any collision only prospectively before data and record it; never replace a seed after seeing its outcome.
- Proposed window tag: `core-readiness-20261226-w2-matched-resource`.
- Proposed fresh output root: `/var/tmp/pding/a7/raw/core-readiness-2816290b-c17dae3f-w2-matched-resource/`. This root includes the recomputed post-re-pin candidate tree and was absent on lambda10 at 2026-12-26T06:50:01Z; recheck nonexistence/no clobber at actual freeze. No root was created by this amendment.
- Proposed archive: `/var/tmp/pding/a7/trees/core-w2-<execution-head8>`, no `.git`, with `TREE_HEAD` equal to the reviewed merged execution head.
- Proposed A7 outer bound: **21,600 s**, one exclusive `slot.sh` job, `A7_MAX_WAIT_S=14400`, `ulimit -n 65536`, CPUs 0–11, nice 10. No extension to recover a failed cell and no concurrent formal/live run.

There are 19 pairs / 38 cells maximum. The amended manifest sets `execution_mode="paired_blocks"`. Within every pair, baseline runs immediately before candidate with identical N/seed/fault/cap. Blocks execute in the order below; scale escalation requires every earlier pair clean.

| block | pairs | N | fault | seeds | cap_s per arm |
|---|---:|---:|---|---|---:|
| Preflight normal | 3 | 64 | none | 20270500–20270502 | 90 |
| Preflight crash | 3 | 64 | SIGKILL/respawn shard0 | 20270500–20270502 | 120 |
| Preflight pause | 3 | 64 | SIGSTOP/SIGCONT shard0 | 20270500–20270502 | 120 |
| Scale normal | 3 | 2048 | none | 20270503–20270505 | 300 |
| Scale normal | 3 | 4096 | none | 20270503–20270505 | 480 |
| Scale crash | 1 | 2048 | SIGKILL/respawn shard0 | 20270506 | 360 |
| Scale pause | 1 | 2048 | SIGSTOP/SIGCONT shard0 | 20270507 | 360 |
| Scale crash | 1 | 4096 | SIGKILL/respawn shard0 | 20270506 | 540 |
| Scale pause | 1 | 4096 | SIGSTOP/SIGCONT shard0 | 20270507 | 540 |

`cap_s` starts at `t0`; `t0=time.time()+5+N/24`, so stagger is additional before the cap window and is not subtracted from the declared cap. The outer-bound calculation charges every one of the 38 arms `cap_s + 5 + N/24 + 120 s` setup/analysis/teardown allowance: caps total 10,260 s, stagger 2,798 s, and allowances 4,560 s, for **17,618 s**. The proposed **21,600 s** bound therefore leaves **3,982 s** margin. This is a worst-case bound, not a duration estimate; no mid-run extension is allowed.

The amended split assigns every proposed cell ID exactly once: 18 preflight IDs, 4 primary IDs (normal scale seed 20270503 at both N=2048 and N=4096), and 16 held-out IDs (normal seeds 20270504/05 plus scale-fault seeds 20270506/07). Post-#756 review corrected the earlier prospective partition, which had mistakenly placed the N=2048 seed-20270504 pair in primary and the N=4096 seed-20270503 pair in held_out. No cell ID, seed, configuration, or raw evidence changed; no W2 cell has run. It is a descriptive/confirmatory Core split, **not N3 analyzer input** and not a calibration/retuning license. Incomplete pairs remain in the raw evidence but are excluded from ratios and disclosed.

## Paired execution behavior (merged in #755; baseline re-pin amended post-#756)

The manifest now opts into `execution_mode="paired_blocks"`. The merged runner validates an even cell list and adjacent distinct-arm/shared-config pairs before output creation. Each pair is attempted once: after an ordinary non-clean `status=ok` first arm, the partner still runs, then execution stops before the next pair with rc=1. Clean pairs advance. Guard/no-clobber failures, `status != "ok"`/harness errors, aborted-host/forced cleanup, and malformed/unreconciled/safety evidence stop immediately without running the partner. Existing output no-clobber, finite JSON, and formal guards remain in force. Default sequential and N3/legacy manifests are unchanged.

## Clean, fault, tail, resource, and stop rules

A clean cell must drain before cap; verify every task; have zero wrong results, missing rows, dependency-order violations, double-accepted ACKs, unexpected errors, dead letters, and unexplained claim-log discrepancies; contain valid complete child outputs; show non-zero intra-project edges, inter-project edges, and mixed-dependency tasks; have claim-hit p99 strictly below the 8 s lease; and pass all source/host/resource guards. Pure inter-only task count is expected to be zero for this Stage-A generator and must be disclosed, not “fixed” by changing the workload.

Crash cells require the SIGKILL shard0 and respawn events plus durable `(task,fence)` log/final-DB reconciliation, including any permitted torn final crash tail. Pause cells require SIGSTOP and SIGCONT events. Missing events, unexplained orphans, or malformed logs are non-clean. Expected stale rejection/reclaim counts are reported, never relabeled as correctness success.

For every cell report per-seed and paired: final status/verified/dead/pending, throughput and peak-5s, wall and wall-to-last-ACK, claim-hit/done/dependency-fetch/ready-wait p50/p95/p99/max, producer lag, CPU ms/verified task (shard+producer), parent CPU separately, lock calls/wait/max, polls, sampled/max RSS, threads/shard, claimed max, reclaims/multi-claim/stale ACKs, readiness/elastic/lock-retry counters, I/O, load/PSI/MemAvailable, `host_cpu_limited`, dependency coverage, output/log integrity, and all errors. Histogram tail values retain their bucket-edge meaning.

Under `paired_blocks`, stop before the next pair after any ordinary non-clean result after attempting both arms, and immediately for host trouble, MemAvailable < 6 GiB, sampled shard+producer RSS sum > 8192 MiB, candidate threads > 32/shard, fd/OOM limits, wrong affinity/nice/slot/source, missing/extra/malformed output, candidate dump/scan/scheduler errors, or unexplained evidence loss. No retune, rerun, replacement seed, cap/lease/worker change, or repeat-until-pass. `infeasible_early`, `host_cpu_limited`, missing records, and incomplete pairs are disclosed as measured.

## Metrics and decision rules

X1 and X4 are mandatory. X4 covers exact archived source/tree/provenance and retained FULL/WAL, `synchronous=FULL`, owner/fence/revision/lease, atomic claim/ACK/release, and stale-rejection tests; it does not claim power-loss testing or other filesystems. The owner’s earlier waiver of additional independent X4 review for #663 is not a PASS and is not extended to new W2 code.

X2 is primary: report matched completion and scale/tail behavior at N=2048/4096, including fault pairs. There is no automatic N=8192/16384 escalation or promotion. X3 is measured and disclosed, not an A3 merge veto: compute per-pair and three-seed median candidate/baseline `resources.cpu_per_verified_task_ms`, throughput, claim/ready tails, RSS, threads, polls, and lock waits for normal scale cells; report fault cells separately because crash snapshots can truncate CPU evidence. Any ratio above the historical 1.10× reference is prominently labeled a cost regression; W1j and #656 remain failed under their original rules. No new threshold is chosen after seeing data.

## Freeze/archive requirements (not yet satisfied)

1. Obtain coordinator/coord-science review of this amendment and an explicit accept-or-fix decision for the disclosed retry asymmetry; obtain a separate explicit A7 assignment. This PR does not freeze or launch W2.
2. At actual freeze, recompute the exact merged execution head/root tree and all source/baseline/candidate hashes, rerun exact-head CI, and record the then-current manifest/split/protocol SHA-256 values. Do not edit historical manifests/results.
3. Recheck seeds 20270500–20270507 and output-root nonexistence immediately before freeze. Freeze the exact merged execution head, archive, manifest, split, window tag, outer bound, and command before any data.
4. Only after explicit assignment, create and verify the archived `TREE_HEAD`, clean source/baseline/candidate trees, exclusive slot lock, CPUs 0–11, nice 10, Python/SQLite/provenance, and no overlapping A7/live workload. Preserve raw JSON, child outputs/logs, claim logs, slot log, manifest/split, and `SHA256SUMS`.

No model calls, paid fallback, rates, secrets, paper edits, N3 analyzer edits, or production changes are included in this prospective W2 amendment (the only code change is the disclosed one-line Core runner baseline re-pin). SnugPy/live-agent runs remain independently held by their own key/model restrictions and are not authorized here.
