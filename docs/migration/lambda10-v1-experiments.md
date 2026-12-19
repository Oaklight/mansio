# Lambda10 Mansio v1 bounded experiments (R0-R3)

Status: **bounded functional experiments done and verified on lambda10**.
**Load/stress/large-scale benchmarks not started (blocked)**: no local site
policy or quota was found on the shared host, so this work stays within the
tiny functional scope set by PR #597. No production change was made.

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

## Host policy and quota findings (read-only probes)

- `/etc/motd` contains only the federal system-use notice.
- No local usage-policy or job-limit file was found in `/etc`, `/opt/cels`,
  `$HOME/ml_lab`, or `~/ml_lab`. `/etc/quotagrpadmins`,
  `/etc/quotatab`, and `/etc/warnquota.conf` are stock package examples.
- `quota -s` exits 1 with no output; the NFS and home mounts show no `quota`
  option (`findmnt`), so hard/soft quotas remain **unconfirmed**.
- No scheduler binaries or container runtime were found; `/etc/security/limits.d`
  is empty. Interactive `ulimit` overrides work (`taskset`, `nice`, `timeout`,
  `ulimit -t/-v/-n/-f` all available).
- The host is shared (`who` shows another user's tmux sessions; load average
  ~0.24 at run time). **未确认**: permission for benchmark/load work on
  shared `lambda10`. Ask site owners before running it.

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

Only R0-R3 are implemented; any other argument exits with status 2. The
runner exits non-zero and prints the failed experiment names if any
experiment subprocess returns non-zero.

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

The final run's `experiment_script_dir` pin `4215fd9` was the working branch
head at run time. After the PR branch history was rewritten to 2 commits (to
drop an old blob flagged by GitGuardian), that SHA is no longer on the
branch, but the script bytes are identical: every manifest `script_sha256`
value matches the committed `scripts/migration/experiments/*` files, and the
same holds for the `script_sha256` fields inside `r0.json`..`r3.json`. The
full source commits are also listed in the report and README.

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

## Reproducible experiment matrix

| ID | Scope | Status on lambda10 | Bounded settings |
| --- | --- | --- | --- |
| R0 | Local correctness: artifact contract/CAS + mailbox + shared DB + permissions + layout | **已完成, 已验证** (14/14 on PR #595 `f704b56`) | 1 CPU, nice 19, ulimits above |
| R1 | Notification latency and auth: functional semantics + tiny sequential cells | **已完成, 已验证** (8/8); load part **未开始 (阻塞)** | 10 sequential requests/cell, 0 concurrent |
| R2 | Crash redelivery and lease fencing: real `SIGKILL` workers + file-open races | **已完成, 已验证** (6/6) | 6 processes, 12 messages max |
| R3 | Coordination patterns and scaling: single-flight, isolation, takeover, supersede, duplicate enqueue | **已完成, 已验证** (6/6) | 1/2/4/8 consumers, 24 messages |
| R4+ | Throughput/load, sustained concurrency, multi-host/fanout, large artifact transfer | **未开始 (阻塞)** | requires site-owner confirmation first |

Every matrix cell has a manifest with commit pins, script SHA-256 values,
worktree dirty flags, parameters, filesystem types, Python and SQLite
versions, commands, and resource limits. The committed result, manifest, and
log files are listed in `results/lambda10-v1/SHA256SUMS` after path
normalization. The manifest `experiment_script_dir` pin `4215fd9` became
unreachable after the branch history rewrite to clear a GitGuardian false
positive; the per-script `script_sha256` values matching the committed script
bytes are the provenance of record for this run.

## Blockers and follow-ups

- Site-owner confirmation of shared-host benchmark policy and quota status:
  **未确认**, not found by read-only probes.
- PR #594 and PR #595 still carry pre-rebase doc citations `#585`/`#587`;
  left untouched per the PR #597 coordination note.
- R1's v0 server ran from the archive ref worktree
  (`checkouts/mansio-v0-archive`, `4e4b2a1`) using the
  `research/auth-diagnosis` harness from the prepared checkout; no v0 source
  was modified.
- No production changes, no host configuration, DNS, SSH, tunnel, or egress
  changes were made.
