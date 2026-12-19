# Lambda10 bounded experiment results (R0-R6)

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

## R6 controlled multi-model matrix (2026-12-19T12:43:31Z-12:51:10Z, script commit `605aca1`)

- `r6.json` / `manifest-r6.json`: 12/12 configs, 24/24 trials (one trial per config and scale 4/8), status `complete`, 0 duplicates, 0 redelivery, all router/planner stages valid, routing Gini 0.0. Completion and oracle correctness 144/144; verified yield 136/144 (94.4%). The only failing cell was `homogeneous:muse-spark-open` scale 8 (verifier truncated at the shared 1024 completion-token cap, verified 0/8; 1 retry, 2 failed attempts). Total calls 127 (121 task-role attempts including 1 retry + 6 probe attempts); tokens 63,594 (62,581 task + 1,013 probe); elapsed 458.814 s; safety stops none; no SQLite artifacts under the shared root.
- `manifest-r6.json`: commit pins, script hashes, parameters, limits, safety, user authorization scope, model aliases, and filesystem checks. Both worktree dirty flags are `false`. Manifests/result script hashes match committed scripts; `summarize_r6.py` was corrected after the run only for display formatting and is not hashed as a call script.
- `r6-muse8-t2048-diag.json` / `manifest-r6-muse8-t2048-diag.json` / `logs/r6-muse8-t2048-diag-20261219T125901Z.log`: separate single-config single-trial diagnostic with `max_tokens=2048`; verified 8/8, 5 task-role calls, 0 retries, 6101 task tokens, plus 1 probe call and 390 probe tokens (6 calls and 6491 tokens total), wall 67,055.6 ms. Not part of the matched matrix.
- `logs/r6-20261219T124331Z.log`: matching primary log.
- Models: requested `inkling-2-small`, `muse-spark-open`, `ergo`, `nemohonk-flash`, `nemohonk-nano`; Rosetta `/v1/models` lists `nemochonk-flash` and `nemochonk-nano` (not `nemohonk-*`), so explicit aliases `nemohonk-flash=nemochonk-flash` and `nemohonk-nano=nemochonk-nano` were passed and recorded; no silent substitution. `muse-spark-open` responses reported `response_model=muse-spark-bf16`; all calls record response model ids. All five availability probes passed; probes are accounted in `ModelRunner` budgets/rate totals.
- Controls: same deterministic arithmetic tasks/oracle, task/model seed `20261219`, scales 4 and 8, 2 worker slots, same prompt templates (SHA-256 recorded), no tools, `max_prompt_chars=4000`, `max_tokens=1024`, temp 0, sequential calls (`concurrency=1`), 60 RPM, 30k TPM, 320 calls, 250k tokens, 900 s budget, 30 s per-call timeout, 1 retry on transport/timeout/HTTP/invalid JSON/schema (no semantic retry). Configs: 5 homogeneous, 4 role-swap around inkling with ergo, 3 mixed teams. Cost is unavailable: Rosetta exposes no pricing metadata, so `cost_usd` and `cost_per_verified_result_usd` are `null`.

## Policy and caveats

- CELS documentation directs CPU-heavy jobs to compute nodes and prohibits them on home/login nodes; lambda10 is listed under the LAMBDA managed compute environment. No site-owner ticket or local quota/policy file was found; manifests record `site_policy_checked: true`, `site_owner_specific_approval: "unconfirmed"`, and `site_policy_confirmed: false`. Authorization is user-level only, within site policy and bounded resource safety: bounded research use of lambda10 + inkling-2-small and the controlled R6 multi-model matrix with explicit limits; it is not a site-owner ticket, quota confirmation, or permission for sustained load.
- Runs used 1-CPU affinity (`taskset -c 0`), `nice -n 19`, outer ulimits (`-t 120`, `-v 2097152` KiB, `-n 256`, `-f 65536` KiB), and worker rlimits (512 MiB AS, 20 s CPU, 128 files, 64 MiB file size). Stop conditions: other-user runnable tasks > 4, available memory < 32 GiB, summed worker max RSS > 2 GiB, per-trial timeout 30 s, total budget 300 s (R4) / 180 s (R5) / 900 s (R6).
- R4 and R5 results are bounded fixed-work observations over 3 repeats (R4) or one pass of 10 predefined cells (R5). R6 is one trial per config and scale (tasks 4 and 8); it is not a repeated, sustained-load, capacity, or statistical-significance claim. Do not treat model rankings or the muse verifier failure as capacity conclusions; the separate 2048-token diagnostic only isolates the token-cap effect.
- R4 observed a single-CPU 32-consumer oversubscription tradeoff for fix `f3dc915`: fairness improves and median throughput improves in several mid-concurrency cells, while wall time and lock wait increase at 32 consumers pinned to one CPU. See `docs/migration/lambda10-v1-experiments.md` for the full table and iteration notes.
