# Lambda10 bounded experiment results (R0-R3)

Final bounded run recorded 2026-12-19T10:06Z on `lambda10` by
`scripts/migration/experiments/run_experiments.sh` at script commit
`4215fd9`, against PR #594 `754e348`, PR #595 `f704b56`, and v0 archive
`4e4b2a1`. This directory is derived from the files written by that run on
lambda10 (`results/lambda10-v1/` and `logs/lambda10-v1/` there; logs are
copied here under `logs/`). Hostnames and absolute home paths were normalized
to `$MANSIO_SHARED_ROOT` / `$MANSIO_LOCAL_ACTIVE` / `$HOME` placeholders for
the public repository; measurements are unchanged. `SHA256SUMS` covers every
committed file here in this normalized form.

- `r0.json` ... `r3.json`: per-case results from the final bounded run
  (14 + 8 + 6 + 6 cases, all passed). Each file echoes its own
  `source_commits` and `script_sha256`.
- `manifest-r0.json` ... `manifest-r3.json`: commit pins, per-script SHA-256
  values, worktree dirty flags, parameters (`MANSIO_R1_SEQ`,
  `MANSIO_R3_MESSAGES`), filesystem types, Python/SQLite versions, commands,
  and resource limits for that run.
- `logs/r0-20261219T100652Z.log` ... `logs/r3-20261219T100700Z.log`: matching
  logs from the final run.
- Historical: `r0-pr595-2d084b8.json` / `manifest-r0-pr595-2d084b8.json`
  (earlier R0 at PR #595 `2d084b8`, object mode `0o444`) and
  `r0-pr595-f704b56.json` / `manifest-r0-pr595-f704b56.json` (first R0 rerun
  at `f704b56`, script commit `34d44fe`). Both are superseded by the final
  `r0.json`, which ran at `f704b56` with object mode `0o400`.

The manifest `experiment_script_dir` pin `4215fd9` was the branch
head at run time; after the PR history rewrite to clear a GitGuardian false
positive that commit is unreachable, but the script bytes are identical and
all manifest `script_sha256` values match the committed scripts. The
per-script `script_sha256` values are the provenance of record.

Durable copies also remain on lambda10 under
`$MANSIO_SHARED_ROOT/results/lambda10-v1/` and
`$MANSIO_SHARED_ROOT/logs/lambda10-v1/`. Only limited
functional checks ran; no load, stress, sustained concurrency, or disk IO
benchmark was executed.
