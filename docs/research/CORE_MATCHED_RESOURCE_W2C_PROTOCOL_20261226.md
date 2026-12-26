# Core matched resource/tail/fault scaling W2C — prospective correction proposal

Status: **prospective_review_only_not_frozen_not_assigned**. This is a docs-only proposal for a new resource-aware N=2048/4096 comparison. No code change, freeze, archive, output root, `slot.sh` call, A7 assignment, model call, or cell launch is authorized by this document, manifest, or split.

W2C does not retry, reseed, amend, or reinterpret W2. The W2 outcome, frozen records, raw evidence, N3 records, A4/A5/W1 history, and all other historical artifacts remain untouched. In particular, W2's negative/incomplete result and its LWA execution/guard failure remain preserved; W2C must not be described as a repair or PASS of that window.

## Reason for a new prospective protocol

W2 executed 20 of 38 cells before stopping. Its launch script omitted `MANSIO_V1_LOCAL_WRITE_ADMISSION=1`; the baseline JSON recorded `local_write_admission=false`, while the candidate recorded `true`. Coord-science classified this as an execution/guard failure invalidating equal-LWA comparability for all 20 executed cells. The N=2048 baseline also stopped early with zero verified tasks, while its candidate partner drained cleanly. No comparative ratio or scale claim was valid.

W2C therefore requires both a fresh protocol/seeds and a reviewed launch/runtime guard before any new data. It does not reuse W2 seeds `20270500–20270507`, W2's tag/root/archive, or the rejected `20270600–20270607` range. The latter was rejected because `20270600`, `20270601`, and `20270602` already occur in `tests/test_core_polling_runner.py` from merged #755 (`af5f2a1b`). The whole suggested range was rejected rather than partially reused.

## Review base and unchanged historical pins

Verified before branching from current main:

| item | value |
|---|---|
| Review base | `6468fc076dab3e601b286a219c4745fd16cbaa0b` (merged #759) |
| Review-base root tree | `273ccc91a7378b4c5a9d8be2abfd6ca2295b4d09` |
| Production head | `2816290b82903cfd32aa70fa558e8bc636d245c8` |
| `src/mansio_v1` tree | `9a42e2171f8ddb2210fe74b96d6255a4355b830d` |
| `research/v1_scale` tree | `6505a5b9d9a26616c1d6d5c3a805515a254279b3` |
| `research/core_polling` tree | `c17dae3fa9431a6fd52bce3bcf5b6a26467dc305` |

These are review-base identities only, not a W2C execution freeze. The later guard PR and freeze merge will change the Core tree and require recomputed pins, exact-head CI, a new archive, and new hashes. `PRODUCTION_HEAD` and production source must remain unchanged unless a separately reviewed scope says otherwise. Historical pins and results are never edited.

## Fresh identity and collision review

- Proposed fresh seeds: **20270700–20270707**.
- Proposed window tag: `core-readiness-20261226-w2c-matched-resource`.
- Proposed fresh output root: `/var/tmp/pding/a7/raw/core-readiness-2816290b-c17dae3f-w2c-matched-resource/` (the tree component must be recomputed after the guard PR; this is not a frozen root).
- Proposed archive: **pending reviewed guard/freeze merge head**; no archive path is assigned here.
- At `2026-12-26T09:44:06Z`, the replacement seeds had no matches in current main, all local Git history, GitHub issue/PR searches, or checked lambda10 raw/tree paths. The proposed output root was absent, and no matching Mansio process was active.

These are proposal-time checks, not a freeze certificate. Repeat current-main/all-history/GitHub/manifest/lambda10 collision checks immediately before freeze and again before launch. Any collision requires a prospective replacement before data; never replace a seed after seeing its outcome. Do not reuse old W2 seeds/root/tag or the rejected 20270600-range.

## Design retained from W2, with new cells only

The proposed manifest retains the same **19 adjacent pairs / 38 cells** design and `execution_mode="paired_blocks"`:

| block | pairs | N | fault | fresh seeds | cap_s per arm |
|---|---:|---:|---|---|---:|
| Preflight normal | 3 | 64 | none | 20270700–20270702 | 90 |
| Preflight crash | 3 | 64 | SIGKILL/respawn shard0 | 20270700–20270702 | 120 |
| Preflight pause | 3 | 64 | SIGSTOP/SIGCONT shard0 | 20270700–20270702 | 120 |
| Scale normal | 3 | 2048 | none | 20270703–20270705 | 300 |
| Scale normal | 3 | 4096 | none | 20270703–20270705 | 480 |
| Scale crash | 1 | 2048 | SIGKILL/respawn shard0 | 20270706 | 360 |
| Scale pause | 1 | 2048 | SIGSTOP/SIGCONT shard0 | 20270707 | 360 |
| Scale crash | 1 | 4096 | SIGKILL/respawn shard0 | 20270706 | 540 |
| Scale pause | 1 | 4096 | SIGSTOP/SIGCONT shard0 | 20270707 | 540 |

Every pair is adjacent `mansio` then `mansio_readiness`, with identical N/seed/fault/workload/cap and distinct arms. Common configuration remains H=0, uniform arrival, eight shards, three jobs/agent × four stages, mean work 2.0 s, arrival window 20 s, `poll_s=0.02`, lease 8000 ms, Mailbox busy timeout 10000 ms, FULL WAL, and `synchronous=FULL`. Candidate resources remain two DB workers and two work workers per shard, readiness min/max interval 0.02/1.0 s, idle rotation 1.0 s, and `max_inflight=128` **per shard** (global upper bound 1024 across eight shards, not a global 128). Legacy baseline in-flight work remains unbounded; this asymmetry is disclosed and is not an equal-inflight control.

The split assigns every proposed cell ID exactly once: 18 preflight IDs, four primary IDs (normal scale seed `20270703` at both N=2048 and N=4096), and 16 held-out IDs (normal seeds `20270704–20270705` and scale-fault seeds `20270706–20270707`). It is descriptive/confirmatory Core metadata, not N3 analyzer input or a calibration/retuning license. Incomplete pairs and any LWA guard mismatch are excluded from ratios and disclosed.

The cap/outer-bound arithmetic is unchanged: caps total 10,260 s, stagger 2,798 s, and 120-second per-cell allowances total 4,560 s, for **17,618 s** worst case. The proposed outer bound remains **21,600 s**, leaving **3,982 s** margin, with `A7_MAX_WAIT_S=14400`, CPUs `0-11`, nice `10`, and `ulimit -n 65536`. This is only a proposed bound; no A7 window is assigned.

## Mandatory LWA launch and runtime guard — later reviewed code PR

**This docs PR implements no guard.** The following is the required minimal specification for a separate reviewed code/test PR and is a launch blocker until merged and verified.

### 1. Launch environment for both arms

The reviewed launch wrapper must contain an explicit, visible assignment:

```bash
export MANSIO_V1_LOCAL_WRITE_ADMISSION=1
```

It must be set before `exec`ing the runner and inherited by the runner, producer, and every shard for **both** `mansio` and `mansio_readiness`. The wrapper must fail before creating output if the effective value is not exactly `1`. It must also export the reviewed window/source/harness heads and recomputed harness tree. A cell-ID suffix such as `-lwa1` is not proof of the effective gate.

### 2. Pre-cell effective-configuration assertion

Before each cell starts, the later runner/guard must verify the effective environment and resolved configuration for that arm. For legacy `BaseCell`, require `cell.local_write_admission is True`; for candidate `CoreCell`/`ArmConfig`, require the resolved `arm.local_write_admission is True`. Both must be JSON boolean true when exported, not `1`, `"true"`, null, or a missing value. Any mismatch fails before child processes or output are created.

The manifest now explicitly sets `local_write_admission=true` on every baseline and candidate cell to make the intended configuration reviewable. This declaration is necessary for review but is not sufficient evidence of runtime enforcement.

### 3. Hard post-cell JSON assertion

After every cell, the guard must parse the published cell JSON and require:

```python
result["cell"]["local_write_admission"] is True
```

The check must use the actual parsed JSON boolean, not truthiness. Missing field, `false`, `0`, `1`, `"true"`, null, malformed JSON, unreadable output, or a mismatched cell ID is an immediate guard failure. Record the asserted value and check identity in `formal_guard` or a dedicated guard field without altering the raw cell result. Output publication remains no-clobber.

### 4. Pair equality and fail-closed continuation

Before continuing beyond an adjacent pair, require both published cell JSONs to record `local_write_admission=true` and require exact boolean equality across the pair. Add `local_write_admission` to the shared pair-validation fields for the later reviewed manifest/guard change. Any missing arm, false/missing value, or pair mismatch stops immediately before the next pair with nonzero rc and preserved evidence.

An LWA failure is a guard failure, not an ordinary non-clean `status=ok` result: do not run the partner after a launch/pre-cell/post-cell mismatch. Only after a cell passes its LWA guard may the existing `paired_blocks` rule attempt the partner following an ordinary non-clean `status=ok` result. Guard/host/malformed/safety failures always stop immediately. Default sequential and N3/legacy behavior must remain unchanged unless separately reviewed.

### 5. Required targeted tests for the later PR

Add offline tests for missing/wrong launch environment, baseline false, candidate false, missing post-cell field, string/numeric true, malformed output, pair mismatch, immediate partner skip, and valid true/true advancement. Verify fail-closed behavior before the next pair and no-clobber preservation. Include a regression test reproducing the W2 omission (baseline false/candidate true) and proving it cannot advance. Run targeted tests and Ruff, then full CI remotely on the exact PR head.

## Retry asymmetry and engineering policy

The disclosed retry difference remains: legacy/threaded paths retry broad `sqlite3.OperationalError` up to three attempts, while production `ElasticScheduler` retries only lock/busy errors and treats stale fencing as terminal. No retry code change is proposed here. Coord-science must explicitly accept or require a separate fix at the later freeze; acceptance does not make an invalid comparison valid.

Prospective A3 remains: X1 correctness/fault recovery and X4 durability mandatory, X2 scale primary, X3 measured/disclosed rather than a merge veto. Original preregistration and failed X3/N3 verdicts remain unchanged. No power-loss, other-filesystem, general-superiority, exactly-once, or promotion claim is made. Any ratio requires complete clean pairs with verified positive denominators and verified LWA=true on both arms; zero-verified/fallback CPU-per-task values are invalid.

## Clean, fault, tail, and stop rules

A clean cell must drain before cap, verify every task, and have zero wrong results, missing rows, dependency-order violations, double-accepted ACKs, unexpected errors, dead letters, and unexplained claim-log discrepancies. It must have valid complete outputs, non-zero intra-project/inter-project/mixed dependency coverage, claim-hit p99 strictly below the 8-second lease, and pass every source/host/resource/LWA guard. Pure inter-only tasks are expected to be zero for this generator and must be disclosed rather than hidden.

Crash cells require SIGKILL/respawn and durable `(task,fence)` log/final-DB reconciliation; pause cells require SIGSTOP/SIGCONT. Missing events, unexplained orphans, malformed evidence, or resource-guard breaches stop immediately. Report per-seed and paired final status, throughput/peak-5s, wall, claim/done/dependency/ready-wait p50/p95/p99/max, producer lag, CPU components and parent CPU separately, lock calls/wait/max, polls, RSS, threads, claimed max, reclaims/stale ACKs, readiness/elastic counters, I/O, host load/PSI/MemAvailable, `host_cpu_limited`, dependency coverage, output/log integrity, LWA guard values, and all errors.

Under `paired_blocks`, ordinary non-clean `status=ok` results may run the partner only after LWA validation, then stop before the next pair. Guard/harness/host/malformed/safety/LWA failures stop immediately without the partner. No retune, rerun, seed replacement, cap/lease/worker change, or repeat-until-pass is allowed.

## Remaining blockers before any freeze or launch

1. **Guard code PR:** implement and review the launch/pre-cell/post-cell/pair LWA assertions and targeted tests above. This docs PR deliberately makes no code change.
2. **Freeze/archive:** merge the guard with exact-head CI; recompute all pins and manifest/split/protocol hashes; create and independently verify a new exact archive and any explicitly listed documentation overlay. No W2 archive may be substituted.
3. **Decision record:** record coord-science's retry-asymmetry accept-or-fix decision and final LWA guard evidence without rewriting W2 history.
4. **A7 assignment:** obtain an explicit exclusive lambda10 assignment after fresh seed/root/no-overlap rechecks. Only then create the fresh output root and call `slot.sh` with the frozen command and bound.

Until all four are satisfied, W2C is prospective review material only: **not frozen, not assigned, not launched**.
