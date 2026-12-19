# Lambda10 Mansio v1 bounded experiments (R0-R6)

Status: **bounded functional checks, the R4 fixed-work scaling ladder, R5 inkling-2-small model-assisted trials, and the R6 controlled multi-model matrix are completed and verified on lambda10**.
R0-R3 passed 34/34. R4 completed 24/24 cells and 72/72 measured trials each for the PR #594 baseline `754e348` and fairness fix `f3dc915` (plus 24 warmups each), with 0 duplicates and 0 redelivery. R5 completed 10/10 model-assisted trials each for baseline and fix with valid plans and 0 duplicates/redelivery. R6 completed 12/12 configs and 24/24 trials (one trial per config and scale 4/8; 144 task outcomes): completion, oracle correctness, and verified yield were 144/144 (100%), with 0 duplicates, 0 redelivery, and all 24 `plan_preserved` checks true; one retry occurred on homogeneous `muse-spark-open` scale 8 when the router first attempt hit `finish_reason=length` at the shared 1024 completion-token cap, and the retry succeeded. R6 is a single-trial bounded matrix on small task counts, not a repeated, sustained-load, or capacity claim. No production change was made.

Policy decision: CELS documentation directs CPU-heavy jobs to compute nodes and prohibits them on home/login nodes; lambda10 is listed in the LAMBDA managed compute environment. No site-owner ticket was found and manifests keep `site_owner_specific_approval: unconfirmed`; the user explicitly confirmed lambda10 + inkling-2-small for Mansio research within actual site policy and bounded resource safety. Runs used 1-CPU affinity, nice 19, ulimits, per-trial and total timeouts, and load/memory stop conditions. R6 used five explicitly requested models under user-level authorization only (no site-owner ticket or quota); see the model-verification and authorization notes below and in the R6 result/manifest.

## Scope and safety constraints

- Every live SQLite database, `-wal`/`-shm` sidecar, and temporary directory
  is under `$MANSIO_LOCAL_ACTIVE` on node-local ext4
  (`local-root-ext4`, 1.5T free, mode `0700`).
- Artifact object bytes and all durable results/logs are under
  `$MANSIO_SHARED_ROOT` on NFSv4.2 (mode `0700`).
  No live SQLite WAL database or multi-node writer is placed on NFS. The
  harness only ever constructs catalog/mailbox database paths under the
  active root; additional post-hoc checks list the shared `artifacts/`
  directory and fail if any `.db`, `-wal`, `-shm`, or `-journal` file appears
  there. That listing does not intercept a misdirected path before the fact.
- Every run pins to one CPU (`taskset -c 0`), runs at `nice -n 19`, and
  applies `ulimit -t 120`, `-v 2097152` KiB, `-n 256`, `-f 65536` KiB.
- No HTTP concurrency tests, `microbench.py`, disk IO benchmarks, sustained
  load, containers, package installs, or production changes were run.
- Source worktrees are isolated detached checkouts under `checkouts/`; PR #594
  (`v1/minimal-core`), PR #595 (`v1/artifact-reduction`), PR #597
  (`docs/lambda10-research-migration`), and `main` were not modified. Two new
  read-only worktrees were added on lambda10: `checkouts/mansio-v0-archive`
  (commit `4e4b2a1`) imports v0 from the archive ref already present in the
  clone, and `checkouts/v1-artifact-reduction-f704b56` tracks the updated
  PR #595 HEAD (`f704b56`) without changing the original `2d084b8` worktree
  `checkouts/v1-artifact-reduction`.
- The runner writes durable output to
  `$MANSIO_SHARED_ROOT/logs/lambda10-v1/` and
  `$MANSIO_SHARED_ROOT/results/lambda10-v1/` on NFS. The committed
  `results/lambda10-v1/` in this branch is derived from those files taken from
  lambda10 in this session (logs are copied into
  `results/lambda10-v1/logs/`); hostnames and absolute home paths were then
  normalized to `$MANSIO_SHARED_ROOT` / `$MANSIO_LOCAL_ACTIVE` / `$HOME`
  placeholders for the public repository, with measurements unchanged.
  `results/lambda10-v1/SHA256SUMS` records SHA-256 for every committed result,
  manifest, and log in this normalized form so a reader can verify them.

## Host policy, quota, and safety findings

- CELS Virtual Helpdesk: home nodes are for light shell access and must never be used for computations; compute nodes are for more CPU-heavy compute jobs (`https://help.cels.anl.gov/docs/getting-started-with-cels-computing/computing-resources/`, `https://help.cels.anl.gov/docs/linux/login-compute-and-home-nodes/`).
- The CELS 240 data center notice lists `LAMBDA` under "Managed compute ... (in 240)" (`https://help.cels.anl.gov/2026/05/13/planned-outage-cels-systems-it-services-240-data-center-may-18-19-2026/`); `/etc/hosts` maps `lambda10` to `140.221.79.20` (`research-host`).
- No local permission/quota file was found; `quota -s` exits 1, the NFS/home mounts show no quota option, `/etc/security/limits.d` is empty, and no scheduler/container runtime was found. `/etc/motd` is the federal system-use notice. `site_owner_specific_approval` is therefore **未确认**; manifests record `site_policy_checked: true` and the source URLs.
- **Authorization basis (user-level only, not site-owner):** the first user message confirmed lambda10 + inkling-2-small for Mansio research within actual site policy and bounded resource safety; the follow-up user message explicitly requested controlled multi-model R6 experiments with muse-spark-open, ergo, nemohonk-flash, nemohonk-nano alongside inkling-2-small, explicit rate limits, and site policy. No site-owner ticket, quota confirmation, or local host policy file exists; these are public CELS policy references and user approval, not site-owner approval. Manifests keep `site_policy_confirmed: false` and `site_owner_specific_approval: "unconfirmed"` and record the user authorization scope and budgets where applicable.
- **Model ID verification (R6):** Rosetta `/v1/models` lists `inkling-2-small`, `muse-spark-open`, `ergo`, `nemochonk-flash`, and `nemochonk-nano`; the requested IDs `nemohonk-flash` and `nemohonk-nano` are absent. R6 passes explicit aliases `nemohonk-flash=nemochonk-flash` and `nemohonk-nano=nemochonk-nano` and records requested/actual IDs and notes; no model is silently substituted. Rosetta exposes no pricing/cost fields, so dollar cost and cost per verified result are `null`/`unavailable`.
- Outer runner limits: `taskset -c 0`, `nice -n 19`, `ulimit -t 120`, `-v 2097152` KiB, `-n 256`, `-f 65536` KiB.
- R4/R5 worker limits: `RLIMIT_AS` 512 MiB, `RLIMIT_CPU` 20 s, `RLIMIT_NOFILE` 128, `RLIMIT_FSIZE` 64 MiB. R4: 30 s per-trial timeout, 300 s total budget, stop if other-user runnable tasks > 4, available memory < 32 GiB, or summed worker max RSS > 2 GiB. R5: 30 s cell timeout, 180 s total budget, 30 s model-call timeout, 1 retry.
- R6 limits (defaults, recorded in manifest/result): sequential model calls (`concurrency=1`), max 60 requests/min, 30,000 tokens/min, 320 total calls, 250,000 total tokens, 900 s total budget, 30 s per-call timeout, 1 retry, 1024 max tokens/call, 4000 prompt chars/call, no tools. Same host contention/memory stop conditions as R4/R5.
- The host contention stop counts runnable tasks owned by other human users (uid not current and uid >= 1000), excluding root/kernel tasks and our own workers. The one-minute load average is recorded but not used as a stop signal because our own fixed-work workers pinned to one CPU inflate it during and shortly after a run.

## Commands

From the checkout on `lambda10`:

```bash
W=$MANSIO_SHARED_ROOT/checkouts/research-lambda10-v1-experiments
# Main R0-R3 across PR #594 754e348 and PR #595 f704b56:
MANSIO_CAS_SRC=$MANSIO_SHARED_ROOT/checkouts/v1-artifact-reduction-f704b56/src \
  bash "$W/scripts/migration/experiments/run_experiments.sh" R0 R1 R2 R3
```

The default `MANSIO_CAS_SRC` points at the original PR #595 worktree
`checkouts/v1-artifact-reduction` (still at `2d084b8`, objects `0444`). The
current PR #595 HEAD `f704b56` enforces owner-only objects (`0400`) and lives
in the separate `checkouts/v1-artifact-reduction-f704b56` worktree, so pass
`MANSIO_CAS_SRC` as above to exercise the current implementation. The
`2d084b8` tree fails the owner-only object-mode assertion by design.

`run_experiments.sh` implements only R0-R5; any other argument (including R6)
exits with status 2. R6 uses `run_multi_model.sh`. The runner exits non-zero
and prints the failed experiment names if any experiment subprocess returns
non-zero.

Additional bounded runs on lambda10 (new isolated worktree
`checkouts/research-lambda10-scaling-ladder`):

```bash
W=$MANSIO_SHARED_ROOT/checkouts/research-lambda10-scaling-ladder
# R4 baseline (PR #594 754e348):
bash "$W/scripts/migration/experiments/run_experiments.sh" R4
# R4 fairness fix (PR #594 f3dc915, separate read-only checkout):
MANSIO_MAILBOX_SRC=$MANSIO_SHARED_ROOT/checkouts/v1-minimal-core-f3dc915/src \
  MANSIO_RUN_LABEL=fix-f3dc915 \
  bash "$W/scripts/migration/experiments/run_experiments.sh" R4
# R5 model-assisted trials (key exported only in the process environment; never recorded):
MANSIO_ROSETTA_API_KEY=... MANSIO_R5_CONNECT_TO=rosetta.service.oaklight.top:443:127.0.0.1:18443 \
  MANSIO_RUN_LABEL=fix-f3dc915 \
  MANSIO_MAILBOX_SRC=$MANSIO_SHARED_ROOT/checkouts/v1-minimal-core-f3dc915/src \
  bash "$W/scripts/migration/experiments/run_experiments.sh" R5
```

R6 controlled multi-model matrix (separate `run_multi_model.sh`; same
worktree and NFS/ext4 roots):

```bash
MANSIO_R6_CONNECT_TO=rosetta.service.oaklight.top:443:127.0.0.1:18443 \
  MANSIO_R6_MODEL_ALIASES=nemohonk-flash=nemochonk-flash,nemohonk-nano=nemochonk-nano \
  MANSIO_ROSETTA_API_KEY=... \
  bash "$W/scripts/migration/experiments/run_multi_model.sh"

# R6 single-cell diagnostic (not part of the matched matrix), max_tokens=2048:
MANSIO_RUN_LABEL=muse8-t2048-diag \
  MANSIO_R6_REQUESTED_MODELS=muse-spark-open MANSIO_R6_SCALES=8 \
  MANSIO_R6_MAX_TOKENS=2048 \
  MANSIO_R6_CONFIG_FILTER=homogeneous:muse-spark-open \
  MANSIO_R6_LIMIT_CONFIGS=1 \
  MANSIO_R6_CONNECT_TO=rosetta.service.oaklight.top:443:127.0.0.1:18443 \
  MANSIO_ROSETTA_API_KEY=... \
  bash "$W/scripts/migration/experiments/run_multi_model.sh"
```

`--requested-models` selects the requested-to-actual model map used by R6;
role-swap and mixed configs still fill missing roles from the resolved map, so
diagnostic runs must also pass `--config-filter` and/or `--limit-configs` to
limit the matrix.

`MANSIO_RUN_LABEL` adds `-<label>` to result, manifest, and log names. On
lambda10 the Rosetta API is reached through the existing reverse tunnel
`127.0.0.1:18443` with TLS SNI `rosetta.service.oaklight.top`; the runners
support this with `MANSIO_R5_CONNECT_TO` / `MANSIO_R6_CONNECT_TO`. The API
key is read from `MANSIO_ROSETTA_API_KEY`, passed over stdin, and never
written to results, manifests, logs, or repository files.

Each experiment writes `$MANSIO_SHARED_ROOT/results/lambda10-v1/<exp>.json`, a
matching `manifest-<exp>.json`, and a timestamped log under
`$MANSIO_SHARED_ROOT/logs/lambda10-v1/`. The runner fails closed unless the
shared root is NFS, the active root is ext4, the Python 3.12 environment and
script paths exist, and the v0 archive worktree is present. Each manifest
records commit pins (`mansio_checkout_shared`, `pr594_minimal_core_src`,
`pr595_artifact_reduction_src`, `v0_archive_worktree`,
`experiment_script_dir`), per-script SHA-256 values, worktree dirty flags,
`MANSIO_R1_SEQ`/`MANSIO_R3_MESSAGES` parameter values, filesystem types,
Python/SQLite versions, command, and resource limits. Each result JSON also
echoes its own `source_commits` and `script_sha256` so a single file is
self-describing.

### Provenance and reproduction note

The final R0-R3 run used `experiment_script_dir` pin `4215fd9`. After the PR
branch history was rewritten to 2 commits (to drop an old blob flagged by
GitGuardian), that SHA is no longer on the branch. The R0-R3 script bytes are
unchanged and match every manifest `script_sha256` value and every
`script_sha256` field inside `r0.json`..`r3.json` except `run_experiments.sh`:
that manifest hash refers to the historical R0-R3 runner at `4215fd9`. The
current runner adds R4/R5 support and label/manifest fields. R4/R5 manifests
and result JSONs at script commit `6cd8719915f6` match all current committed
`scripts/migration/experiments/*` files. R6 primary and diagnostic manifests
and results at script commit `d343ceb34d99` match the committed
`r6_multi_model.py`, `model_http.py`, `scaling_runtime.py`, `common.py`, and
`run_multi_model.sh`; `summarize_r6.py` was corrected after the runs (display
column `wall_ms.p50` and header counts) and is not part of the call-script
hashes. The full source commits are also listed in the report and README.

Provenance annotation for R4/R5: their manifests record
`pr595_artifact_reduction_src: 2d084b8d45fd`, which is the runner's default
checkout pointer to the original PR #595 worktree. R4/R5 exercise the
minimal-core mailbox and do not exercise the artifact CAS path; PR #595 HEAD is
`f704b56` and the final R0 run used `f704b56`. The R4/R5 manifests are left as
generated to preserve the executed record; this pin is a pre-existing
provenance annotation only and does not affect R4/R5 measurements.

## Baseline unit tests re-verified (PR #597 smoke script)

`smoke_lambda10.sh` on the prepared checkouts: PR #594 mailbox 29 passed,
PR #595 artifact suite 56 passed, auth-diagnosis 8 passed + 1 skipped (no v0
checkout at that time), and `storage_layout_smoke.py` PASS. After creating the
v0 archive worktree, the previously skipped auth parity test was run
separately with `MANSIO_V0_ROOT` pointing at it: 9 passed in 0.46 s.

## Results (final bounded run 2026-12-19T10:06Z, python 3.12.16, sqlite 3.54.1)

Manifest pins for the final run: `mansio_checkout_shared` `2810140`,
`pr594_minimal_core_src` `754e348`, `pr595_artifact_reduction_src` `f704b56`,
`v0_archive_worktree` `4e4b2a1`, `experiment_script_dir` `4215fd9`; all three
worktree dirty flags were `false`. Commit pins are recorded as 12-character
shorts in the result/manifest JSON to avoid a GitGuardian generic high-entropy
false positive on 40-hex commit SHAs; the short pin resolves uniquely in the
repository.

### R0 local correctness — 14/14 passed

Script: `scripts/migration/experiments/r0_local_correctness.py`.
Covers artifact lifecycle on NFS object bytes with an ext4 catalog
(publish/resolve/modes, access control and forged references, integrity and
reopen, GC grace/lease/staging, fsync-failure modes), mailbox state machine on
ext4 (lifecycle/idempotency/FIFO, exact lease boundary fence, supersede and
same-owner takeover, dead-letter and scoped recovery), shared-database open
order in both directions with `PRAGMA user_version=7` and foreign tables
preserved, schema-version and unversioned-table rejection without overwrite,
0600 file modes under `umask 000` with the parent directory unchanged, and no
SQLite files under the shared root.

PR #595 HEAD moved from `2d084b8` to `f704b56` during this work (owner-only
CAS permission fix plus a top-level `Mailbox` re-export). The fixture at
`2d084b8` creates objects with mode `0o444`; `f704b56` creates them with
`0o400` and tightens directories to `0o700`. The R0 object-mode assertion
checks the semantic invariant (`mode & 0o077 == 0` and `mode & 0o222 == 0`),
not a literal octal value. The final run used `f704b56` and recorded
`object_mode` `0o400`. The earlier `2d084b8` run at script commit `be8d081`
is kept as `r0-pr595-2d084b8.json` / `manifest-r0-pr595-2d084b8.json` and is
superseded for current PR #595; it is not the current object permission.

### R1 notification latency and auth — 8/8 passed

Script: `scripts/migration/experiments/r1_notification_auth.py`.
Functional auth decisions on the v0 server against a temporary ext4 database:
`/health` 200 without auth, `/v1/auth/check` reports
`auth_mode=required, has_tokens=true`, valid user token 200, missing header
401, invalid token 401, wrong scheme 401, legacy `pzt-` token 200, rotated
old token 401, rotated new token 200, disabled account 403; `none` profile
reports `auth_mode=disabled` and serves `/v1/query` unauthenticated; health
200 in every cell.

Tiny sequential latency cells (10 requests per cell, one HTTP client, 0
concurrent requests; host was shared and noise-limited, so treat these as
bounded functional timings, not capacity measurements). Each result JSON
cell carries the same caveat as `interpretation` and `concurrency_requests: 0`.

| tokens | profile | p50 ms | p95 ms |
|---:|---|---:|---:|
| 1 | none | 0.855 | 0.877 |
| 1 | real | 1.725 | 2.837 |
| 1 | fixed | 1.112 | 1.164 |
| 100 | none | 0.882 | 0.915 |
| 100 | real | 1.933 | 1.988 |
| 100 | fixed | 1.118 | 1.146 |

The expected direction holds at 100 tokens (production `real` auth adds about
1.04 ms p50 over transport-only `none`; indexed `fixed` adds about 0.24 ms),
but 10 sequential requests cannot establish the v0 concurrency collapse; that
remains the separate #586 profile and needs approval before any load run. Keep
this caveat with the table wherever the numbers are reused.

### R2 crash redelivery and lease fencing — 6/6 passed

Script: `scripts/migration/experiments/r2_crash_redelivery.py`, plus
`mailbox_worker.py` child processes killed with real `SIGKILL`.

- Kill mid-transaction: uncommitted row absent after reopen, committed row
  preserved, `PRAGMA integrity_check=ok`.
- Kill after claim commit before ack: pre-crash state stays `claimed`;
  takeover after lease expiry gives `attempt=2, fence=2`, revision delta 2;
  the old worker's late ack in a new process returns `StaleFence(fenced)`;
  the new worker's ack commits once and its replay is idempotent.
- Idempotent ack replay after lease expiry is accepted.
- Six processes opening one fresh database under `umask 000`: one
  `mailbox_meta` row, `user_version=0`, 0600 modes, all six messages stored.
- Six processes draining 12 messages: total acked 12, every message attempt 1,
  zero duplicates.
- No SQLite sidecar files under the shared root after the run. The
  `umask 000` cells write only to the ext4 active root; the shared-root
  listing check covers them.

### R3 coordination patterns and process-count scaling — 6/6 passed

Script: `scripts/migration/experiments/r3_coordination_patterns.py`.
Fixed work: 24 messages and 1/2/4/8 consumer processes (not sustained load).
Workers start at a synchronization barrier and report `claim_attempts` and
`empty_polls` so the single-consumer distribution is measured, not inferred.

| consumers | messages | acked | duplicates | per-worker acked | worker `claim_attempts`/`empty_polls` | wall ms |
|---:|---:|---:|---:|---|---|---:|
| 1 | 24 | 24 | 0 | 24 | 24/0 | 112.91 |
| 2 | 24 | 24 | 0 | 24, 0 | 24/0; 1/1 | 183.42 |
| 4 | 24 | 24 | 0 | 0, 24, 0, 0 | 1/1; 24/0; 1/1; 1/1 | 351.73 |
| 8 | 24 | 24 | 0 | 0, 0, 0, 0, 24, 0, 0, 0 | 1/1 (x7); 24/0 | 709.19 |

Per-recipient isolation across 4 processes passed. Six competing consumers
after a crashed worker's lease expired produced one winner
(`attempt=2, fence=2`) and five `None` claims. Cross-process supersede on an
acked message at a stale revision raised `RevisionConflict`; at the current
revision it raised `InvalidTransition`; supersede of a pending message at
revision 1 reopened it (`revision=2, fence=1, pending`). Six processes
enqueueing the same id/body stored one row at revision 1; conflicting bodies
with one id returned a mix of `ok` and `IdConflict` with one stored row.

Observation, not a defect: in the fixed-drain cells one worker consumed the
entire batch while others exited after one empty poll. This is expected
FIFO/single-flight behavior for a tiny preloaded queue, not a starvation
result for a live stream; a fair-share measurement is deferred to the
approved load phase.

## R4 bounded scaling ladder (PR #594 baseline vs fairness fix)

Scripts: `scripts/migration/experiments/r4_scaling_ladder.py`,
`scaling_runtime.py`, `scaling_worker.py`, and `compare_r4.py`.

Design:
- Cells: messages `24,100,300,1000` x consumers `1,2,4,8,16,32`; 1 warmup plus 3 measured repeats per cell. Warmups are recorded and excluded from aggregates.
- Each trial creates a fresh SQLite WAL database under `$MANSIO_LOCAL_ACTIVE/` (node-local ext4) and removes it after extracting metrics. No SQLite file is created under NFS.
- Workers start from a shared start-file barrier. `work_ms=1` simulates 1 ms of per-message work between claim and ack; lease is 30 s; busy timeout is 10 s.
- Metrics: per-worker acked/claimed/empty polls, Gini over all consumer counts (including zero-work workers), per-message queue latency (enqueue complete to ack; includes pre-barrier worker spawn), barrier-to-ack latency, claim-to-ack service latency, p50/p95/p99, throughput, lock wait from a test-side timed `_tx` wrapper around lock acquisition (including SQLite busy waits or `_begin_immediate` retries), worker CPU/max RSS, duplicates, redelivery (attempt > 1), dead/not-acked DB state, and WAL locality.
- Final runs used script commit `6cd8719915f6`; baseline source `754e348ad930`, fix source `f3dc915781d4` (PR #594, fairness research script/results in PR #599). All three worktree dirty flags are `false` in the final manifests.

### R4 iteration and diagnosis record

- The first instrumentation wrapper replaced `_tx` with a raw `BEGIN IMMEDIATE`. In fix `f3dc915` the constructor sets `PRAGMA busy_timeout = 0` and `_begin_immediate` performs the bounded jittered Python retry, so the raw wrapper bypassed the fix and produced a false `database is locked` at `m24-c2`. The worker now calls `_begin_immediate(conn)` when present; this preserves both baseline and fix lock-acquisition semantics and measures the full lock wait in both.
- The first full fix run failed at `m1000-c32` warmup with SQLite `disk I/O error` because the worker `RLIMIT_FSIZE` of 16 MiB was reached while the WAL grew during 1000 messages and 32 consumers. Raising the worker file-size limit to 64 MiB (matching the outer runner limit) made the cell pass; this was a test-limit issue, not a product defect.
- An initial stop condition based on one-minute load average tripped on our own 32-worker trials and on root NFS kernel threads while logs were written. The final condition counts runnable tasks of other human users and excludes root/kernel tasks.

### R4 results (lambda10, 2026-12-19T12:09:42Z-12:14:51Z, 2m34s per run)

Baseline `r4.json`: 24/24 cells, 72/72 measured trials, 24 warmups, all passed. Fix `r4-fix-f3dc915.json`: 24/24 cells, 72/72 trials, 24 warmups, all passed. Every trial had duplicates 0, redelivery 0, all rows `acked`, WAL on local ext4, and no SQLite files under the shared root. Medians across 3 repeats; `b -> f` means baseline `754e348` -> fix `f3dc915`. Queue latency includes pre-barrier spawn wait; full barrier-to-ack and service percentiles plus all per-trial rows are in the JSON files.

| messages | consumers | Gini acked b -> f | wall ms b -> f | msg/s b -> f | queue p50 ms b -> f | queue p95 ms b -> f | queue p99 ms b -> f | lock wait total ms b -> f | active workers b -> f | dup/redel b -> f |
|---:|---:|---|---:|---:|---|---|---|---:|---|---|
| 24 | 1 | 0.0000 -> 0.0000 | 54.0 -> 52.6 | 444.5 -> 456.6 | 114.3 -> 113.1 | 133.7 -> 131.4 | 135.7 -> 133.0 | 0.4 -> 0.4 | 1 -> 1 | 0/0 -> 0/0 |
| 24 | 2 | 0.0833 -> 0.0000 | 39.1 -> 47.7 | 613.7 -> 503.5 | 169.5 -> 174.9 | 178.3 -> 186.1 | 186.0 -> 195.7 | 17.3 -> 22.0 | 2 -> 2 | 0/0 -> 0/0 |
| 24 | 4 | 0.4375 -> 0.2292 | 55.8 -> 62.9 | 429.7 -> 381.6 | 318.5 -> 323.8 | 336.4 -> 344.8 | 352.7 -> 357.8 | 142.7 -> 96.2 | 3 -> 4 | 0/0 -> 0/0 |
| 24 | 8 | 0.7396 -> 0.3750 | 69.8 -> 93.8 | 343.8 -> 255.9 | 629.3 -> 662.3 | 636.4 -> 714.9 | 682.0 -> 728.1 | 258.3 -> 351.5 | 3 -> 7 | 0/0 -> 0/0 |
| 24 | 16 | 0.8490 -> 0.4635 | 168.7 -> 173.9 | 142.3 -> 138.0 | 1286.9 -> 1367.3 | 1363.4 -> 1473.7 | 1419.8 -> 1503.0 | 742.4 -> 1256.2 | 4 -> 12 | 0/0 -> 0/0 |
| 24 | 32 | 0.9219 -> 0.5755 | 73.7 -> 330.6 | 325.7 -> 72.6 | 2766.6 -> 2941.6 | 2777.5 -> 3142.7 | 2787.4 -> 3158.9 | 2561.3 -> 5395.6 | 3 -> 17 | 0/0 -> 0/0 |
| 100 | 1 | 0.0000 -> 0.0000 | 215.4 -> 213.7 | 464.4 -> 468.1 | 213.0 -> 213.1 | 291.3 -> 290.0 | 297.6 -> 296.8 | 1.5 -> 1.6 | 1 -> 1 | 0/0 -> 0/0 |
| 100 | 2 | 0.0000 -> 0.0200 | 150.5 -> 174.6 | 664.6 -> 572.7 | 245.0 -> 271.9 | 293.7 -> 319.4 | 298.5 -> 321.9 | 94.5 -> 122.5 | 2 -> 2 | 0/0 -> 0/0 |
| 100 | 4 | 0.2650 -> 0.0850 | 162.8 -> 143.6 | 614.2 -> 696.1 | 387.0 -> 390.6 | 427.3 -> 420.6 | 444.2 -> 441.4 | 331.1 -> 302.8 | 4 -> 4 | 0/0 -> 0/0 |
| 100 | 8 | 0.5600 -> 0.1375 | 180.8 -> 175.7 | 553.2 -> 569.2 | 731.5 -> 728.8 | 768.3 -> 764.6 | 793.2 -> 803.0 | 1132.1 -> 824.2 | 4 -> 8 | 0/0 -> 0/0 |
| 100 | 16 | 0.8313 -> 0.2437 | 236.0 -> 275.1 | 423.6 -> 363.5 | 1411.8 -> 1439.9 | 1451.1 -> 1561.0 | 1514.7 -> 1608.9 | 2681.4 -> 2633.8 | 4 -> 16 | 0/0 -> 0/0 |
| 100 | 32 | 0.9050 -> 0.2888 | 193.3 -> 541.3 | 517.3 -> 184.7 | 2899.3 -> 2993.8 | 2928.7 -> 3307.5 | 2984.4 -> 3357.8 | 6074.1 -> 10648.3 | 5 -> 31 | 0/0 -> 0/0 |
| 300 | 1 | 0.0000 -> 0.0000 | 594.3 -> 607.6 | 504.8 -> 493.7 | 453.6 -> 467.1 | 658.6 -> 676.8 | 673.3 -> 689.4 | 4.7 -> 4.9 | 1 -> 1 | 0/0 -> 0/0 |
| 300 | 2 | 0.0100 -> 0.0000 | 418.9 -> 504.5 | 716.2 -> 594.7 | 411.1 -> 491.0 | 546.0 -> 642.6 | 556.3 -> 647.3 | 235.3 -> 377.1 | 2 -> 2 | 0/0 -> 0/0 |
| 300 | 4 | 0.2467 -> 0.0617 | 365.3 -> 362.6 | 821.2 -> 827.3 | 519.5 -> 548.1 | 615.8 -> 626.1 | 625.0 -> 630.5 | 799.5 -> 786.3 | 4 -> 4 | 0/0 -> 0/0 |
| 300 | 8 | 0.5225 -> 0.1058 | 437.5 -> 386.9 | 685.7 -> 775.4 | 852.9 -> 856.6 | 970.2 -> 929.3 | 987.4 -> 964.5 | 2598.9 -> 2115.3 | 6 -> 8 | 0/0 -> 0/0 |
| 300 | 16 | 0.7392 -> 0.1196 | 597.8 -> 525.7 | 501.8 -> 570.7 | 1594.5 -> 1596.1 | 1688.9 -> 1694.5 | 1750.5 -> 1771.9 | 7399.2 -> 6031.2 | 6 -> 16 | 0/0 -> 0/0 |
| 300 | 32 | 0.8825 -> 0.1804 | 428.2 -> 843.4 | 700.7 -> 355.7 | 3097.8 -> 3182.1 | 3168.0 -> 3452.7 | 3204.4 -> 3617.6 | 13396.9 -> 20647.1 | 5 -> 32 | 0/0 -> 0/0 |
| 1000 | 1 | 0.0000 -> 0.0000 | 1845.9 -> 1782.3 | 541.7 -> 561.1 | 1165.7 -> 1138.4 | 1852.6 -> 1789.5 | 1912.9 -> 1850.7 | 19.5 -> 20.3 | 1 -> 1 | 0/0 -> 0/0 |
| 1000 | 2 | 0.0110 -> 0.0110 | 1303.7 -> 1331.1 | 767.0 -> 751.3 | 910.2 -> 945.0 | 1387.3 -> 1414.9 | 1426.9 -> 1452.1 | 768.9 -> 851.7 | 2 -> 2 | 0/0 -> 0/0 |
| 1000 | 4 | 0.2395 -> 0.0200 | 1215.7 -> 970.6 | 822.5 -> 1030.2 | 1042.7 -> 900.9 | 1427.2 -> 1194.0 | 1460.1 -> 1220.5 | 2926.0 -> 2041.7 | 4 -> 4 | 0/0 -> 0/0 |
| 1000 | 8 | 0.3728 -> 0.0410 | 1179.5 -> 947.7 | 847.8 -> 1055.2 | 1320.9 -> 1224.1 | 1647.1 -> 1470.3 | 1670.7 -> 1491.5 | 7088.7 -> 5385.7 | 7 -> 8 | 0/0 -> 0/0 |
| 1000 | 16 | 0.6379 -> 0.0596 | 1115.4 -> 1115.8 | 896.5 -> 896.2 | 1948.1 -> 1924.1 | 2273.7 -> 2233.1 | 2299.3 -> 2272.6 | 15994.1 -> 13877.2 | 9 -> 16 | 0/0 -> 0/0 |
| 1000 | 32 | 0.8061 -> 0.1037 | 1272.8 -> 2031.0 | 785.6 -> 492.4 | 3402.3 -> 3814.7 | 3706.5 -> 4478.7 | 3734.7 -> 4727.3 | 32652.9 -> 56063.0 | 10 -> 32 | 0/0 -> 0/0 |

Observations, bounded to this 1-CPU fixed-work ladder:
- The fix sharply reduces Gini and raises active worker count in multi-consumer cells (for example `1000/8` Gini 0.3728 -> 0.0410, active 7 -> 8; `300/32` 0.8825 -> 0.1804, active 5 -> 32; `1000/32` 0.8061 -> 0.1037, active 10 -> 32). All 72 measured trials per run had zero duplicates and zero redelivery.
- Median throughput improves in several mid-concurrency cells (for example `100/4` 614.2 -> 696.1 msg/s, `300/8` 685.7 -> 775.4, `1000/4` 822.5 -> 1030.2, `1000/8` 847.8 -> 1055.2). At 32 consumers pinned to one CPU, wall time and total lock wait rise (for example `1000/32` wall 1272.8 -> 2031.0 ms, lock wait 32652.9 -> 56063.0 ms) as all workers become active and contend on one core. This is an oversubscription/fairness tradeoff in this harness, not a capacity conclusion.
- Three measured repeats per cell and one pinned CPU cannot establish capacity or statistical significance; a fair-share conclusion for live streams or multi-CPU placement needs a separate approved campaign.

## R5 model-assisted coordination trials (inkling-2-small)

Script: `scripts/migration/experiments/r5_model_coordination.py`.

Design:
- Model: `inkling-2-small` via Rosetta `/v1/chat/completions`, sequential calls (concurrency 1), `max_tokens=1024`, temperature 0, 30 s timeout, at most 1 retry. On lambda10 the call uses the existing TLS tunnel (`MANSIO_R5_CONNECT_TO=rosetta.service.oaklight.top:443:127.0.0.1:18443`). The API key is read from `MANSIO_ROSETTA_API_KEY`, never recorded, and `api_key_recorded` is `false`.
- Trial design: the model assigns `M` fixed tasks to `C` per-recipient consumer queues as a balanced JSON plan. The real mailbox then executes the plan with synchronized workers (1 ms simulated work per message, same ext4-only SQLite rules and worker limits). We verify plan JSON validity/coverage, that execution matches the assigned queues, duplicates, redelivery, and DB state.
- Cells: `24:{2,4,8,16,32}` and `100:{2,4,8,16,32}` (10 measured trials); warmup `8:2` (excluded from aggregates). Total budget 180 s; same host contention/memory stop conditions as R4.
- Cost: Rosetta `/v1/models` metadata exposes no pricing fields; each result records `cost_usd: null`, `cost_status: "unavailable"`, and the reason. Token usage and model latency are recorded per call and per trial.

### R5 results (lambda10, baseline 12:15:18Z-12:16:07Z; fix 12:21:19Z-12:22:04Z)

Baseline `r5.json` (`754e348`) and fix `r5-fix-f3dc915.json` (`f3dc915`): 10/10 measured trials passed, 10/10 plans valid, 0 fallbacks, 0 duplicates, 0 redelivery. Model calls: 11 per run including warmup (10 measured + 1 warmup); all calls succeeded. Measured-call tokens per run: prompt 1190, completion 4607, reasoning 2969, total 5797. Warmup tokens: prompt 119, completion 131, reasoning 96, total 250. Total including warmup per run: prompt 1309, completion 4738, reasoning 3065, total 6047. Model latency per measured call: baseline p50 2644 ms, p95 4232 ms, min 1728 ms, max 4232 ms; fix p50 2612 ms, p95 4212 ms, min 1680 ms, max 4212 ms; total model-call time 27.9 s baseline and 27.4 s fix. Cost: unavailable/null for both.

| messages | consumers | model latency ms | total tokens | prompt/completion/reasoning | plan valid | plan Gini | mailbox wall ms baseline | mailbox wall ms fix | acked Gini baseline -> fix | dup/redel |
|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| 24 | 2 | 1897 | 355 | 119/236/169 | True | 0.0000 | 64.4 | 51.1 | 0.0000 -> 0.0000 | 0/0 |
| 24 | 4 | 1728 | 354 | 119/235/164 | True | 0.0000 | 83.4 | 68.9 | 0.0000 -> 0.0000 | 0/0 |
| 24 | 8 | 1854 | 379 | 119/260/181 | True | 0.0000 | 150.6 | 106.6 | 0.0000 -> 0.0000 | 0/0 |
| 24 | 16 | 2551 | 510 | 119/391/296 | True | 0.1667 | 867.6 | 206.4 | 0.1667 -> 0.1667 | 0/0 |
| 24 | 32 | 3021 | 526 | 119/407/280 | True | 0.2500 | 1772.1 | 411.9 | 0.2500 -> 0.2500 | 0/0 |
| 100 | 2 | 3651 | 762 | 119/643/424 | True | 0.0000 | 150.1 | 211.3 | 0.0000 -> 0.0000 | 0/0 |
| 100 | 4 | 3284 | 738 | 119/619/396 | True | 0.0000 | 197.5 | 191.8 | 0.0000 -> 0.0000 | 0/0 |
| 100 | 8 | 2644 | 569 | 119/450/219 | True | 0.0200 | 249.3 | 207.7 | 0.0200 -> 0.0200 | 0/0 |
| 100 | 16 | 3069 | 690 | 119/571/324 | True | 0.0300 | 981.6 | 340.8 | 0.0300 -> 0.0300 | 0/0 |
| 100 | 32 | 4232 | 914 | 119/795/516 | True | 0.0350 | 2595.1 | 578.9 | 0.0350 -> 0.0350 | 0/0 |

Aggregate mailbox medians (baseline -> fix): wall 223.4 -> 207.1 ms; throughput 223.5 -> 321.0 msg/s; lock wait total median 703.9 -> 663.6 ms; max lock wait 34584 -> 10377 ms; queue p50 755.6 -> 700.0 ms; queue p95 841.9 -> 783.0 ms; queue p99 846.7 -> 801.7 ms. All model calls succeeded and every plan covered tasks 0..M-1 exactly once; the model plan Gini matched the executed per-worker distribution in these trials. Sample count is 10 trials per run plus one warmup; this is a repeated bounded workflow check, not a capacity or cost/pricing claim.

## R6 controlled multi-model matrix (lambda10, 2026-12-19T13:29:54Z-13:38:04Z)

Scripts: `scripts/migration/experiments/r6_multi_model.py`,
`run_multi_model.sh`, `model_http.py`; markdown summary:
`summarize_r6.py`. Primary evidence: `results/lambda10-v1/r6.json`,
`manifest-r6.json`, `logs/r6-20261219T132954Z.log`.

Models and availability:
- Rosetta `/v1/models` was queried at `2026-12-19T13:29:55Z` and returned 43 model ids. The requested ids `inkling-2-small`, `muse-spark-open`, `ergo`, `nemohonk-flash`, and `nemohonk-nano` were mapped through explicit caller aliases: `nemohonk-flash` and `nemohonk-nano` are absent from the API and were explicitly aliased to `nemochonk-flash` and `nemochonk-nano`; the mapping and notes are recorded in the result, with no silent substitution. All calls also record the API `response_model`: `muse-spark-open` responses reported `muse-spark-bf16`; the others reported the requested id.
- All five availability probes succeeded (`ok=true`). The result has 5 probe records and 5 probe attempts (no probe retry); probe calls use `ModelRunner`, share the budget/rate accounting, and are included in the totals (`model_calls_total=126`, `total_tokens_all_calls=63,716`).
- Rosetta `/v1/models` metadata exposes no pricing fields. `cost_usd` and `cost_per_verified_result_usd` are `null` with `cost_status="unavailable"`; this is not a zero-cost claim.

Controls and design:
- Same deterministic arithmetic task set and oracle for every config, task seed and model seed `20261219`, scales `4` and `8` tasks, 2 worker slots, no tools, `max_prompt_chars=4000`, `max_tokens=1024`, temperature 0, concurrency 1 (sequential calls), 60 requests/min, 30,000 tokens/min, 320 total calls, 250,000 total tokens, 900 s total budget, 30 s per-call timeout, and at most 1 retry on transport/timeout/HTTP/invalid-JSON/schema errors (no semantic retry on wrong answers). Prompt template SHA-256 values, roles, and task-set hashes are recorded in `controls` and `tasks_by_scale`.
- Each trial routes task ids to worker slots (router), assigns an execution order per slot (planner), runs the planned per-recipient queues through the real SQLite WAL mailbox on node-local ext4, solves each non-empty slot (worker), and checks candidates (verifier). Verified yield means oracle-correct **and** verifier-verified. Model role is recorded per call; `single_model` and `distinct_models` distinguish homogeneous, role-swap, and mixed teams.
- Mailbox metrics are measured from actual execution state, not constants: `duplicates` counts redundant acks from collected acked message ids, `duplicate_claims`/`duplicate_messages` compare actual claim/message-id counts with unique sets, and `plan_preserved` checks DB messages against the planned slot assignment (ids, recipients, acked status, claim order per slot, ack-id coverage, and ack result text). Aggregates include `plan_preserved_count` and `mailbox_duplicate_claims`.
- Config set: 5 homogeneous single-model configs (`inkling-2-small`, `muse-spark-open`, `ergo`, `nemochonk-flash`, `nemochonk-nano`); 4 `role_swap` configs around inkling-2-small with `ergo` substituted in one role at a time (`router=ergo`, `planner=ergo`, `worker=ergo`, `verifier=ergo`); 3 mixed configs: `mixed:inkling_router_planner_flash_worker_ergo_verifier`, `mixed:inkling_router_muse_planner_nano_worker_flash_verifier`, and `mixed:four_model_roles` (inkling router, muse planner, ergo worker, flash verifier).

Iteration and failure record:
- The first R6 attempt failed at `homogeneous:inkling-2-small` scale 8 because the router prompt included full task text; the model exhausted the token budget with `finish_reason=length` and empty content. The router prompt was changed to task ids only (commit `605aca1`), and the matrix was rerun. Review fixes in that commit also route probes through `ModelRunner`, quote manifest command arguments, and record user-authorization scope.
- A subsequent review identified that `duplicates` and `plan_preserved` were constants in the first harness version. Commit `d343ceb` changed them to measured values from actual mailbox claims, acks, DB messages, and planned assignments; the primary matrix and diagnostic were rerun with that script. Two intermediate reruns were discarded after upstream Rosetta failures (read timeouts in 2 trials, HTTP 521 gateway errors in 13 trials); they are not used as results. The final run started after a five-model upstream health check returned HTTP 200 for all models.
- In the final matrix, one model-call failure occurred: `homogeneous:muse-spark-open` scale 8 router attempt 1 returned `finish_reason=length` with empty content (1024 completion-token cap); the single allowed retry succeeded. There were 0 timeouts, 0 semantic retries, and no remaining stage failures; all 24 trials verified 100%.
- A separate single-config single-trial diagnostic (`r6-muse8-t2048-diag.json`, `manifest-r6-muse8-t2048-diag.json`, `logs/r6-muse8-t2048-diag-20261219T130749Z.log`) reran `homogeneous:muse-spark-open` at scale 8 with `max_tokens=2048`: verified 8/8, 5 task-role calls, 0 retries, 5834 task tokens, plus 1 probe call and 390 probe tokens (6 calls and 6224 tokens total), wall 66,123.8 ms; `plan_preserved=true`, duplicates 0. It is not part of the matched matrix and is not used as a matched baseline; it shows the same cell can pass under a larger completion cap and illustrates token-cap sensitivity.

Results (status=complete, 12/12 configs, 24/24 trials, one trial per config and scale):
- `elapsed_s=489.808` (within 900 s), no safety stop, 0 duplicates, 0 duplicate claims, 0 duplicate messages, 0 redelivery, 0 not-acked, no mailbox errors, all 24 `plan_preserved=true`, no SQLite artifacts under the shared root, all router/planner stages valid, routing Gini `0.0` for every trial. Call accounting: 121 task-role attempts (including 1 retry) + 5 probe attempts = 126 total calls; 63,308 task tokens + 408 probe tokens = 63,716 total tokens; rate-limit wait total 1,216.8 ms.
- Completion, oracle correctness, and verified yield were each 144/144 (100%). Verifier agreement was 12/12 per config with 0 false accepts and 0 false rejects. Cost fields are `null`/`unavailable`.

| config | type | roles (r/p/w/v) | trials | completion | oracle | verified yield | verifier agree | false acc/rej | calls | retries | timeouts | failures | latency p50/p95 ms | tokens (p/c/r/total) | tokens/verified | cost USD | cost/verified |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | --- | ---: | ---: | ---: | ---: | --- | --- | ---: | --- | --- |
| homogeneous:inkling-2-small | homogeneous | r=inkling-2-small / p=inkling-2-small / w=inkling-2-small / v=inkling-2-small | 2 | 100.0% | 100.0% | 100.0% | 12/12 | 0/0 | 10 | 0 | 0 | 0 | 2028/3169 | 1758/2950/1866/4708 | 392.3333 | unavailable | unavailable |
| homogeneous:muse-spark-open | homogeneous | r=muse-spark-open / p=muse-spark-open / w=muse-spark-open / v=muse-spark-open | 2 | 100.0% | 100.0% | 100.0% | 12/12 | 0/0 | 11 | 1 | 0 | 1 | 18070/24366 | 3113/8586/7708/11699 | 974.9167 | unavailable | unavailable |
| homogeneous:ergo | homogeneous | r=ergo / p=ergo / w=ergo / v=ergo | 2 | 100.0% | 100.0% | 100.0% | 12/12 | 0/0 | 10 | 0 | 0 | 0 | 1053/3594 | 1794/2867/1899/4661 | 388.4167 | unavailable | unavailable |
| homogeneous:nemochonk-flash | homogeneous | r=nemochonk-flash / p=nemochonk-flash / w=nemochonk-flash / v=nemochonk-flash | 2 | 100.0% | 100.0% | 100.0% | 12/12 | 0/0 | 10 | 0 | 0 | 0 | 1281/2212 | 1596/1821/1130/3417 | 284.75 | unavailable | unavailable |
| homogeneous:nemochonk-nano | homogeneous | r=nemochonk-nano / p=nemochonk-nano / w=nemochonk-nano / v=nemochonk-nano | 2 | 100.0% | 100.0% | 100.0% | 12/12 | 0/0 | 10 | 0 | 0 | 0 | 990.6/1855 | 1596/1985/1248/3581 | 298.4167 | unavailable | unavailable |
| role_swap:router=ergo | role_swap | r=ergo / p=inkling-2-small / w=inkling-2-small / v=inkling-2-small | 2 | 100.0% | 100.0% | 100.0% | 12/12 | 0/0 | 10 | 0 | 0 | 0 | 2050/3339 | 1762/3023/1969/4785 | 398.75 | unavailable | unavailable |
| role_swap:planner=ergo | role_swap | r=inkling-2-small / p=ergo / w=inkling-2-small / v=inkling-2-small | 2 | 100.0% | 100.0% | 100.0% | 12/12 | 0/0 | 10 | 0 | 0 | 0 | 1855/3098 | 1750/2750/1698/4500 | 375.0 | unavailable | unavailable |
| role_swap:worker=ergo | role_swap | r=inkling-2-small / p=inkling-2-small / w=ergo / v=inkling-2-small | 2 | 100.0% | 100.0% | 100.0% | 12/12 | 0/0 | 10 | 0 | 0 | 0 | 2568/7902 | 1748/3315/2345/5063 | 421.9167 | unavailable | unavailable |
| role_swap:verifier=ergo | role_swap | r=inkling-2-small / p=inkling-2-small / w=inkling-2-small / v=ergo | 2 | 100.0% | 100.0% | 100.0% | 12/12 | 0/0 | 10 | 0 | 0 | 0 | 1860/6728 | 1808/3164/2031/4972 | 414.3333 | unavailable | unavailable |
| mixed:inkling_router_planner_flash_worker_ergo_verifier | mixed | r=inkling-2-small / p=inkling-2-small / w=nemochonk-flash / v=ergo | 2 | 100.0% | 100.0% | 100.0% | 12/12 | 0/0 | 10 | 0 | 0 | 0 | 1507/6355 | 1732/2701/1781/4433 | 369.4167 | unavailable | unavailable |
| mixed:inkling_router_muse_planner_nano_worker_flash_verifier | mixed | r=inkling-2-small / p=muse-spark-open / w=nemochonk-nano / v=nemochonk-flash | 2 | 100.0% | 100.0% | 100.0% | 12/12 | 0/0 | 10 | 0 | 0 | 0 | 1535/18509 | 1868/3616/2846/5484 | 457.0 | unavailable | unavailable |
| mixed:four_model_roles | mixed | r=inkling-2-small / p=muse-spark-open / w=ergo / v=nemochonk-flash | 2 | 100.0% | 100.0% | 100.0% | 12/12 | 0/0 | 10 | 0 | 0 | 0 | 2132/17229 | 1934/4071/3188/6005 | 500.4167 | unavailable | unavailable |

| config | scale | tasks | completion | oracle | verified | calls | tokens | wall ms | p50/p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| homogeneous:inkling-2-small | 4 | 4 | 100.0% | 100.0% | 100.0% | 5 | 2098 | 10873 | 1882/3169 |
| homogeneous:inkling-2-small | 8 | 8 | 100.0% | 100.0% | 100.0% | 5 | 2610 | 11323 | 2133/3080 |
| homogeneous:muse-spark-open | 4 | 4 | 100.0% | 100.0% | 100.0% | 5 | 5150 | 77758 | 18070/19551 |
| homogeneous:muse-spark-open | 8 | 8 | 100.0% | 100.0% | 100.0% | 6 | 6549 | 110051 | 16095/24366 |
| homogeneous:ergo | 4 | 4 | 100.0% | 100.0% | 100.0% | 5 | 1919 | 8015 | 1053/2862 |
| homogeneous:ergo | 8 | 8 | 100.0% | 100.0% | 100.0% | 5 | 2742 | 10016 | 1546/3594 |
| homogeneous:nemochonk-flash | 4 | 4 | 100.0% | 100.0% | 100.0% | 5 | 1448 | 6745 | 1281/1726 |
| homogeneous:nemochonk-flash | 8 | 8 | 100.0% | 100.0% | 100.0% | 5 | 1969 | 7677 | 1460/2212 |
| homogeneous:nemochonk-nano | 4 | 4 | 100.0% | 100.0% | 100.0% | 5 | 1565 | 5643 | 990.6/1385 |
| homogeneous:nemochonk-nano | 8 | 8 | 100.0% | 100.0% | 100.0% | 5 | 2016 | 6110 | 1042/1855 |
| role_swap:router=ergo | 4 | 4 | 100.0% | 100.0% | 100.0% | 5 | 2165 | 10448 | 1861/3339 |
| role_swap:router=ergo | 8 | 8 | 100.0% | 100.0% | 100.0% | 5 | 2620 | 11741 | 2316/3148 |
| role_swap:planner=ergo | 4 | 4 | 100.0% | 100.0% | 100.0% | 5 | 1955 | 8466 | 1751/2388 |
| role_swap:planner=ergo | 8 | 8 | 100.0% | 100.0% | 100.0% | 5 | 2545 | 11058 | 2003/3098 |
| role_swap:worker=ergo | 4 | 4 | 100.0% | 100.0% | 100.0% | 5 | 2084 | 12173 | 2568/4001 |
| role_swap:worker=ergo | 8 | 8 | 100.0% | 100.0% | 100.0% | 5 | 2979 | 17711 | 3055/7902 |
| role_swap:verifier=ergo | 4 | 4 | 100.0% | 100.0% | 100.0% | 5 | 2137 | 9217 | 1752/3102 |
| role_swap:verifier=ergo | 8 | 8 | 100.0% | 100.0% | 100.0% | 5 | 2835 | 14911 | 2110/6728 |
| mixed:inkling_router_planner_flash_worker_ergo_verifier | 4 | 4 | 100.0% | 100.0% | 100.0% | 5 | 1938 | 8419 | 1345/3149 |
| mixed:inkling_router_planner_flash_worker_ergo_verifier | 8 | 8 | 100.0% | 100.0% | 100.0% | 5 | 2495 | 13625 | 1663/6355 |
| mixed:inkling_router_muse_planner_nano_worker_flash_verifier | 4 | 4 | 100.0% | 100.0% | 100.0% | 5 | 2440 | 23817 | 1535/18509 |
| mixed:inkling_router_muse_planner_nano_worker_flash_verifier | 8 | 8 | 100.0% | 100.0% | 100.0% | 5 | 3044 | 23803 | 2255/16833 |
| mixed:four_model_roles | 4 | 4 | 100.0% | 100.0% | 100.0% | 5 | 2821 | 24851 | 2132/13450 |
| mixed:four_model_roles | 8 | 8 | 100.0% | 100.0% | 100.0% | 5 | 3184 | 25709 | 2371/17229 |

Observations, bounded to this one trial per cell and small task counts:
- All 12 configs verified 12/12 outcomes in this run. `nemochonk-flash` and `nemochonk-nano` used fewer tokens per verified result (284.75 and 298.42) than `inkling-2-small` (392.33), `ergo` (388.42), and the mixed teams (369.42, 457.0, 500.42); homogeneous `muse-spark-open` used 974.92 tokens/verified (including its retry and long latency). Role-swap configs ranged from 375.0 to 421.92 tokens/verified.
- Homogeneous `muse-spark-open` and the mixed teams with muse as planner had the highest latencies (`muse` p50 18.1 s/p95 24.4 s; mixed p95 16.8-18.5 s), while homogeneous flash/nano had the lowest p50 (1.3 s / 1.0 s). Per-call and per-role latency distributions are in `r6.json`.
- Because n=1 per config/scale, scales are only 4 and 8 tasks, cost is unavailable, and upstream conditions produced retries/timeouts across rerun history, R6 does not establish capacity, production scheduling policy, statistical ranking, or scale success. Repeated trials and R6+ sustained/fan-out tests require separate approval and budgets.

## Reproducible experiment matrix

| ID | Scope | Status on lambda10 | Bounded settings |
| --- | --- | --- | --- |
| R0 | Local correctness: artifact contract/CAS + mailbox + shared DB + permissions + layout | **已完成, 已验证** (14/14 on PR #595 `f704b56`) | 1 CPU, nice 19, ulimits above |
| R1 | Notification latency and auth: functional semantics + tiny sequential cells | **已完成, 已验证** (8/8); load part **未开始** | 10 sequential requests/cell, 0 concurrent |
| R2 | Crash redelivery and lease fencing: real `SIGKILL` workers + file-open races | **已完成, 已验证** (6/6) | 6 processes, 12 messages max |
| R3 | Coordination patterns and scaling: single-flight, isolation, takeover, supersede, duplicate enqueue | **已完成, 已验证** (6/6) | 1/2/4/8 consumers, 24 messages |
| R4 | Fixed-work scaling ladder: 4 message levels x 6 consumer levels, warmup + 3 repeats, fairness/lock/CPU/memory, baseline vs fix | **已完成, 已验证** (24/24 cells, 72/72 trials each for `754e348` and `f3dc915`) | 1 CPU, nice 19, 1 ms work/message, 30 s timeout, 300 s budget, stop thresholds above |
| R5 | Model-assisted coordination trials with `inkling-2-small`: plan allocation + SQLite execution, tokens/latency/cost | **已完成, 已验证** (10/10 trials each for baseline and fix) | sequential model calls, 1 retry, 1024 max tokens, 180 s budget, same worker limits |
| R6 | Controlled multi-model matrix: 5 homogeneous + 4 role-swap + 3 mixed teams; scales 4 and 8 tasks; prompt/seed/tools/budget/rate controls; tokens/latency/verified yield; measured mailbox duplicates/plan preservation | **已完成, 已验证** (12/12 configs, 24/24 trials; 144/144 verified; all plan_preserved true; 0 duplicates; 1 retry on muse router) | sequential calls, 60 RPM/30k TPM, 320 calls/250k tokens/900 s, 1024 max tokens, 1 retry, same worker limits |
| R6+ | Sustained load, multi-host/fan-out, large artifact transfer, capacity campaign | **未开始** | requires site-owner confirmation and allocated compute resources; not started |

Every matrix cell has a manifest with commit pins, script SHA-256 values,
worktree dirty flags, parameters, filesystem types, Python and SQLite
versions, commands, and resource limits. The committed result, manifest, and
log files are listed in `results/lambda10-v1/SHA256SUMS` after path
normalization; the per-script `script_sha256` values are the provenance of
record for each run.

## Blockers and follow-ups

- Site-owner ticket/confirmation for shared-host benchmark policy and quotas: **未确认**. CELS public policy was checked and lambda10 is classified as a LAMBDA managed compute environment; the bounded R4/R5/R6 runs stayed within 1 CPU/nice 19/ulimits and stop conditions, with no site-owner ticket on file. User-level authorization covers the bounded research runs and models, not a site-owner quota or sustained load; R6+ sustained load or multi-host capacity work remains **未开始** until site-owner confirmation and an allocated host are available.
- R4 fairness comparison reports a single-CPU 32-consumer oversubscription tradeoff for fix `f3dc915`: fairness improves and mid-concurrency median throughput improves, while wall and lock wait rise at 32 consumers on one pinned CPU. A follow-up can evaluate the fix with multiple allowed CPUs or tuned retry backoff before drawing capacity conclusions.
- R0-R3 provenance: the final R0-R3 run used script commit `4215fd9`, whose branch history was rewritten to drop a GitGuardian-flagged blob; that commit is unreachable and the per-script `script_sha256` values are the provenance of record. R0-R3 `script_sha256` values match the committed scripts except `run_experiments.sh`, whose manifest hash is the historical R0-R3 runner before R4/R5 support was added. R4/R5 final runs used script commit `6cd8719915f6`; R6 primary and diagnostic runs used script commit `d343ceb34d99`; every manifest and result `script_sha256` matches the committed scripts (R6 manifests also hash `run_multi_model.sh`). `summarize_r6.py` was corrected after the runs only for display formatting and is not hashed as a call script.
- R6 model caveats: `nemohonk-flash`/`nemohonk-nano` are not Rosetta API ids and were used only through the explicit `nemochonk-*` aliases recorded in the result; `muse-spark-open` responses report `muse-spark-bf16` in `response_model`. R6 cost is unavailable, n=1 per config/scale, and tasks are only 4/8 items; one muse scale-8 router attempt hit the 1024 completion-token cap and succeeded on retry. Two intermediate fixed-metric reruns were discarded after upstream Rosetta read timeouts (2 trials) and HTTP 521 gateway errors (13 trials); the final run completed after an upstream health check. Do not treat the matrix as a repeated or capacity result.
- PR #594 and PR #595 still carry pre-rebase doc citations `#585`/`#587`; left untouched per the PR #597 coordination note.
- R1's v0 server ran from the archive ref worktree (`checkouts/mansio-v0-archive`, `4e4b2a1`) using the `research/auth-diagnosis` harness from the prepared checkout; no v0 source was modified.
- No production changes, no host configuration, DNS, SSH, tunnel, or egress changes were made; R5 reused the existing lambda10-to-Rosetta TLS tunnel.
