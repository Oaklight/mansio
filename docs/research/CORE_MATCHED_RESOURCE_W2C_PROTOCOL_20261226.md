# Core matched resource/tail/fault scaling W2C — frozen pending A7 assignment

Status: **frozen_pending_A7_assignment; NOT LAUNCHED**. Execution head `4b552ad9a227fa7c8a99347456123116cfe3c24b` (merged #761) and exact archive `/var/tmp/pding/a7/trees/core-w2c-4b552ad9` are verified. Coord-science **ACCEPT** of the disclosed retry asymmetry is carried forward; no retry code changed. Fresh seeds `20270700–20270707` and output-root absence were rechecked at `2026-12-26T10:12:57Z`. No `slot.sh` call, A7 assignment/job, output-root creation, model call, or cell launch has occurred. Explicit exclusive A7 assignment and launch-time no-overlap/no-clobber/LWA-wrapper checks remain mandatory. See `CORE_W2C_FREEZE_PIN_4B552AD9_20261226.md`.

W2C does not retry, reseed, amend, or reinterpret W2. The W2 outcome, frozen records, raw evidence, N3 records, A4/A5/W1 history, and all other historical artifacts remain untouched. In particular, W2's negative/incomplete result and its LWA execution/guard failure remain preserved; W2C must not be described as a repair or PASS of that window.

## Reason for a new prospective protocol

W2 executed 20 of 38 cells before stopping. Its launch script omitted `MANSIO_V1_LOCAL_WRITE_ADMISSION=1`; the baseline JSON recorded `local_write_admission=false`, while the candidate recorded `true`. Coord-science classified this as an execution/guard failure invalidating equal-LWA comparability for all 20 executed cells. The N=2048 baseline also stopped early with zero verified tasks, while its candidate partner drained cleanly. No comparative ratio or scale claim was valid.

W2C therefore uses a fresh protocol/seeds and the launch/runtime guard merged in #761; no new data is authorized until the remaining freeze-review and A7 gates are satisfied. It does not reuse W2 seeds `20270500–20270507`, W2's tag/root/archive, or the rejected `20270600–20270607` range. The latter was rejected because `20270600`, `20270601`, and `20270602` already occur in `tests/test_core_polling_runner.py` from merged #755 (`af5f2a1b`). The whole suggested range was rejected rather than partially reused.

## Frozen execution identity and archive verification

| item | value |
|---|---|
| Execution head / `TREE_HEAD` | `4b552ad9a227fa7c8a99347456123116cfe3c24b` (merged #761) |
| Execution-head root tree | `7b0c18eeb36b5871018a59aa108fb8739a6e3bc7` |
| Production head | `2816290b82903cfd32aa70fa558e8bc636d245c8` |
| `src/mansio_v1` tree | `9a42e2171f8ddb2210fe74b96d6255a4355b830d` |
| `research/v1_scale` tree | `6505a5b9d9a26616c1d6d5c3a805515a254279b3` |
| `research/core_polling` tree | `5e345ea3449077717f2240f9b921428608718f28` |
| Base archive | `/var/tmp/pding/a7/trees/core-w2c-4b552ad9` |
| Base `SHA256SUMS` SHA-256 | `ab001c7343c2fa2e67b486734295e0a6700e685371fe9a826db8f6075cbd7bd1` |
| External overlay report | `/var/tmp/pding/a7/trees/core-w2c-4b552ad9-overlay-verification.json` |

The base archive contains no `.git`; independent Git-object reconstruction matched the execution-head root and all three assigned subtree trees. Root `SHA256SUMS` covers all 1,653 payload files, including `TREE_HEAD` and nested research checksum files, and every entry passed independent coverage/hash verification. The archive-local merged runner accepted `paired_blocks` with 38 cells/19 valid pairs, effective LWA=1, and every cell LWA=true. Validation used bytecode-disabled isolated Python; the archive fingerprint was identical before/after and zero caches were created.

PR #761 merged the required LWA guard with green verify/GitGuardian. This freeze documentation PR makes **no code change**. The execution-head root tree above identifies commit `4b552ad9`; any final non-executable documentation overlay has a separately recorded final content tree in the external report and must not be confused with the execution-head root. Executable source, baseline, and Core trees remain byte-identical to the pins above. Historical pins/results are not edited.

## Frozen identity and collision review

- Frozen fresh seeds: **20270700–20270707**.
- Frozen window tag (not assigned): `core-readiness-20261226-w2c-matched-resource`.
- Frozen fresh output root (not created): `/var/tmp/pding/a7/raw/core-readiness-2816290b-5e345ea3-w2c-matched-resource/`.
- Verified base archive: `/var/tmp/pding/a7/trees/core-w2c-4b552ad9`, no `.git`, with `TREE_HEAD=4b552ad9a227fa7c8a99347456123116cfe3c24b`.
- At `2026-12-26T10:12:57Z`, seeds had no matches outside the three W2C proposal documents in current main/all local Git history, no GitHub issue/PR matches, and no matches in checked lambda10 raw/tree paths. The output root and archive path were absent before archive creation; no matching Mansio process was active.

Repeat current-main/all-history/GitHub/manifest/lambda10 collision and output-root/no-clobber checks immediately before any explicitly assigned launch. Any mismatch stops launch; never replace a seed after seeing its outcome. Do not reuse old W2 seeds/root/tag/archive or the rejected 20270600-range.

## Frozen design, with new cells only

The frozen manifest retains the same **19 adjacent pairs / 38 cells** design and `execution_mode="paired_blocks"`:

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

The frozen split assigns every frozen cell ID exactly once: 18 preflight IDs, four primary IDs (normal scale seed `20270703` at both N=2048 and N=4096), and 16 held-out IDs (normal seeds `20270704–20270705` and scale-fault seeds `20270706–20270707`). It is descriptive/confirmatory Core metadata, not N3 analyzer input or a calibration/retuning license. Incomplete pairs and any LWA guard mismatch are excluded from ratios and disclosed.

The cap/outer-bound arithmetic is unchanged: caps total 10,260 s, stagger 2,798 s, and 120-second per-cell allowances total 4,560 s, for **17,618 s** worst case. The frozen A7 outer bound (not assigned) is **21,600 s**, leaving **3,982 s** margin, with `A7_MAX_WAIT_S=14400`, CPUs `0-11`, nice `10`, and `ulimit -n 65536`. The bound is frozen, but no A7 window is assigned.

## Merged LWA guard and remaining launch-wrapper requirement

The required guard is **implemented and merged in PR #761** at execution head `4b552ad9`; this freeze docs PR makes no code change. The merged runner enforces the following for `paired_blocks` only:

1. **Effective environment before output:** `main` requires `MANSIO_V1_LOCAL_WRITE_ADMISSION == "1"` before formal guards or output-root creation. Missing/wrong values return nonzero before output.
2. **Pre-cell effective configuration:** every arm requires strict `cell.local_write_admission is True`; candidate resolution additionally requires strict `ArmConfig.local_write_admission is True`. Truthiness, numeric 1, strings, null, and missing values do not pass.
3. **Published post-cell JSON:** after every executed cell, the runner parses `<cell_id>.json`, rejects malformed/unreadable output and duplicate keys, requires matching top-level `cell_id`, and requires `result["cell"]["local_write_admission"] is True`. Missing, false, string, numeric, null, or mismatched values fail closed. Legacy unrelated diagnostic NaN values remain parseable; the LWA field itself must be JSON boolean true.
4. **Evidence metadata:** raw published JSON is never rewritten. The in-memory returned result gains a dedicated `lwa_guard` field, and a separate no-clobber `<cell_id>.lwa_guard.json` sidecar records `check_identity=paired_blocks.post_cell_lwa_v1`, cell identity, asserted value, published filename, and published SHA-256. Sidecar failure is a guard failure; existing sidecars are not overwritten.
5. **Pair equality and stop:** `local_write_admission` is in `_PAIR_SHARED_FIELDS`; both post-cell records must have matching identities and equal strict-true values before advancing. LWA failures return nonzero immediately and skip partner/next pair with evidence preserved. Only after a cell passes its LWA guard may ordinary non-clean `status=ok` partner behavior apply. Default sequential/N3/legacy paths do not invoke these checks.

The future launch wrapper must still visibly execute `export MANSIO_V1_LOCAL_WRITE_ADMISSION=1` before `exec`ing the runner, with the exact frozen window/source/harness heads and Core tree inherited by runner, producer, and every shard for both arms. It must fail before output if the effective value is not exactly `1`. No launch wrapper is created by this docs PR; a cell-ID suffix is not proof of the effective gate.

PR #761 added targeted offline tests for missing/wrong environment, baseline/candidate false, missing/false/string/numeric/null post-cell values, malformed output, identity/pair mismatch, first- and second-arm partner/next-pair stops, valid true/true advancement, sidecar no-clobber/raw preservation, default-mode exclusion, and the actual frozen-W2 rejection/W2C acceptance regression. Focused runner+N3+shard tests passed **67**, Ruff passed, and full CI passed on merge.

## Retry asymmetry and engineering policy

The disclosed retry difference remains: legacy/threaded paths retry broad `sqlite3.OperationalError` up to three attempts, while production `ElasticScheduler` retries only lock/busy errors and treats stale fencing as terminal. No retry code change is made in this record. Coord-science **ACCEPT** of the disclosed asymmetry is carried forward from the W2 review for this system-level comparison; no retry code changed and no identical-policy claim is made. Acceptance does not make an invalid comparison valid.

Prospective A3 remains: X1 correctness/fault recovery and X4 durability mandatory, X2 scale primary, X3 measured/disclosed rather than a merge veto. Original preregistration and failed X3/N3 verdicts remain unchanged. No power-loss, other-filesystem, general-superiority, exactly-once, or promotion claim is made. Any ratio requires complete clean pairs with verified positive denominators and verified LWA=true on both arms; zero-verified/fallback CPU-per-task values are invalid.

## Clean, fault, tail, and stop rules

A clean cell must drain before cap, verify every task, and have zero wrong results, missing rows, dependency-order violations, double-accepted ACKs, unexpected errors, dead letters, and unexplained claim-log discrepancies. It must have valid complete outputs, non-zero intra-project/inter-project/mixed dependency coverage, claim-hit p99 strictly below the 8-second lease, and pass every source/host/resource/LWA guard. Pure inter-only tasks are expected to be zero for this generator and must be disclosed rather than hidden.

Crash cells require SIGKILL/respawn and durable `(task,fence)` log/final-DB reconciliation; pause cells require SIGSTOP/SIGCONT. Missing events, unexplained orphans, malformed evidence, or resource-guard breaches stop immediately. Report per-seed and paired final status, throughput/peak-5s, wall, claim/done/dependency/ready-wait p50/p95/p99/max, producer lag, CPU components and parent CPU separately, lock calls/wait/max, polls, RSS, threads, claimed max, reclaims/stale ACKs, readiness/elastic counters, I/O, host load/PSI/MemAvailable, `host_cpu_limited`, dependency coverage, output/log integrity, LWA guard values, and all errors.

Under `paired_blocks`, ordinary non-clean `status=ok` results may run the partner only after LWA validation, then stop before the next pair. Guard/harness/host/malformed/safety/LWA failures stop immediately without the partner. No retune, rerun, seed replacement, cap/lease/worker change, or repeat-until-pass is allowed.

## A7 assignment requirements (freeze complete; launch not assigned)

1. Coord-science/coordinator must review this freeze PR and the external overlay report, then explicitly assign one exclusive lambda10 A7 window. This record does not call `slot.sh` or launch a cell.
2. Immediately before assignment/launch, recheck seeds `20270700–20270707`, output-root nonexistence, no overlapping A7/live workload, exact `TREE_HEAD`, execution/root/src/baseline/Core trees, final overlay changed paths/hashes, and final root `SHA256SUMS`. Stop for any mismatch; do not silently rebase, reseed, or substitute an archive.
3. The launch wrapper must visibly export `MANSIO_V1_LOCAL_WRITE_ADMISSION=1` and the exact frozen heads/tree for both arms, then pass the merged pre-cell/post-cell/pair guards. No wrapper or output root is created by this documentation record.
4. The base archive had no overlay at initial verification. The final overlay is limited to the three non-executable W2C documentation files listed in the freeze record/external report; the split and all executable files remain byte-identical. Final hashes and final content tree are recorded externally in `/var/tmp/pding/a7/trees/core-w2c-4b552ad9-overlay-verification.json`.
5. Only after explicit assignment, create the fresh output root and call `slot.sh` with the frozen command/bound. Preserve raw JSON, sidecars, child outputs/logs, claim logs, slot log, manifest/split, and `SHA256SUMS`. No mid-run extension, retune, seed replacement, or repeat-until-pass.

Until explicit assignment and those launch-time checks are complete, W2C is **frozen pending A7 assignment, not launched**.

No model calls, paid fallback, rates, secrets, paper edits, N3 analyzer edits, or production/code changes are included in this post-freeze documentation record. The previously merged #761 contains the guard code; this record changes documentation only. SnugPy/live-agent runs remain independently held by their own key/model restrictions and are not authorized here.
