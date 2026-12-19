# Lambda10 bounded experiment results (R0-R5)

Committed results are byte copies of files written on `lambda10` under
`/nfs/ml_lab/projects/ml_lab/pding/mansio-v1/results/lambda10-v1/` and
`/nfs/ml_lab/projects/ml_lab/pding/mansio-v1/logs/lambda10-v1/` (logs are
copied here under `logs/`). `SHA256SUMS` covers every committed file in this
directory. Live SQLite WAL databases stayed under node-local ext4
`/var/tmp/pding/mansio-v1/active/`; only artifacts, logs, and results are on
NFS.

## R0-R3 bounded functional checks (2026-12-19T10:06Z, script commit `4215fd9`)

- `r0.json` ... `r3.json`: per-case results (14 + 8 + 6 + 6 cases, all passed). Each file echoes its own `source_commits` and `script_sha256`.
- `manifest-r0.json` ... `manifest-r3.json`: commit pins, per-script SHA-256 values, worktree dirty flags, parameters (`MANSIO_R1_SEQ`, `MANSIO_R3_MESSAGES`), filesystem types, Python/SQLite versions, commands, and resource limits.
- `logs/r0-20261219T100652Z.log` ... `logs/r3-20261219T100700Z.log`: matching logs.
- Historical: `r0-pr595-2d084b8.json` / `manifest-r0-pr595-2d084b8.json` (earlier R0 at PR #595 `2d084b8`, object mode `0o444`) and `r0-pr595-f704b56.json` / `manifest-r0-pr595-f704b56.json` (first R0 rerun at `f704b56`, script commit `34d44fe`). Both are superseded by the final `r0.json`, which ran at `f704b56` with object mode `0o400`. The `4215fd9` project pin is no longer on the branch after a history rewrite that dropped a GitGuardian-flagged blob. R0-R3 script bytes match every manifest `script_sha256` except `run_experiments.sh`, whose hash is the historical R0-R3 runner before R4/R5 support was added.

## R4 bounded scaling ladder (2026-12-19T12:09Z-12:15Z, script commit `6cd8719915f6`)

- `r4.json` / `manifest-r4.json`: baseline PR #594 `754e348ad930`, 24/24 cells, 72/72 measured trials, 24 warmups, all passed with 0 duplicates and 0 redelivery. Cells: messages 24/100/300/1000 x consumers 1/2/4/8/16/32, 1 warmup + 3 repeats, 1 ms work/message.
- `r4-fix-f3dc915.json` / `manifest-r4-fix-f3dc915.json`: fairness fix PR #594 `f3dc915781d4`, 24/24 cells, 72/72 trials, 24 warmups, all passed with 0 duplicates and 0 redelivery.
- `r4-comparison.json`: cell-by-cell comparison produced by `compare_r4.py`; all 24 common cells are correct. `fix_correct=True`.
- `logs/r4-20261219T120942Z.log` and `logs/r4-fix-f3dc915-20261219T121830Z.log`: matching logs.
- All final manifests have worktree dirty flags `false`. Each trial result includes per-worker counts, Gini, queue/barrier/service percentiles (p50/p95/p99), lock-wait stats, CPU/max RSS, transaction timings, and correctness checks. Warmups are recorded separately and excluded from aggregate medians.

## R5 model-assisted coordination trials (2026-12-19T12:15Z-12:22Z, script commit `6cd8719915f6`)

- `r5.json` / `manifest-r5.json`: baseline `754e348ad930`; 10/10 trials passed, 10/10 valid model plans, 0 fallbacks, 0 duplicates, 0 redelivery. 11 model calls including warmup; measured tokens total 5797 (prompt 1190, completion 4607, reasoning 2969); warmup tokens total 250 (prompt 119, completion 131, reasoning 96).
- `r5-fix-f3dc915.json` / `manifest-r5-fix-f3dc915.json`: fairness fix `f3dc915781d4`; 10/10 trials passed with the same token counts per run; model latency and mailbox execution recorded per trial.
- `logs/r5-20261219T121517Z.log` and `logs/r5-fix-f3dc915-20261219T122119Z.log`: matching logs.
- Model: `inkling-2-small` via Rosetta `/v1/chat/completions`, accessed on lambda10 through the existing TLS tunnel (`127.0.0.1:18443`, SNI `rosetta.service.oaklight.top`). The API key was supplied through `MANSIO_ROSETTA_API_KEY` in the process environment and is not present in any file. Rosetta `/v1/models` metadata exposes no pricing fields, so `cost_usd` is `null` with `cost_status: "unavailable"`; token usage and latency are recorded.

## Policy and caveats

- CELS documentation directs CPU-heavy jobs to compute nodes and prohibits them on home/login nodes; lambda10 is listed under the LAMBDA managed compute environment. No site-owner ticket was found; manifests record `site_policy_checked: true`, `site_owner_specific_approval: "unconfirmed"`, and `site_policy_confirmed: false`. The user confirmed bounded research use of lambda10 + inkling-2-small within site policy and bounded resource safety.
- Runs used 1-CPU affinity (`taskset -c 0`), `nice -n 19`, outer ulimits (`-t 120`, `-v 2097152` KiB, `-n 256`, `-f 65536` KiB), and worker rlimits (512 MiB AS, 20 s CPU, 128 files, 64 MiB file size). Stop conditions: other-user runnable tasks > 4, available memory < 32 GiB, summed worker max RSS > 2 GiB, per-trial timeout 30 s, total budget 300 s (R4) / 180 s (R5).
- R4 and R5 results are bounded fixed-work observations over 3 repeats (R4) or one pass of 10 predefined cells (R5). They are not sustained-load, capacity, or statistical-significance claims.
- R4 observed a single-CPU 32-consumer oversubscription tradeoff for fix `f3dc915`: fairness improves and median throughput improves in several mid-concurrency cells, while wall time and lock wait increase at 32 consumers pinned to one CPU. See `docs/migration/lambda10-v1-experiments.md` for the full table and iteration notes.
