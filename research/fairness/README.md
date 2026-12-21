# v1 mailbox fairness diagnosis and model-assisted coordination trials

Date: 2026-12-19
Scope: Mansio v1 minimal-core mailbox, PR #594 (`v1/minimal-core`).
Fix commit on PR #594: `f3dc915` (on top of `754e348`); PR #594 later advanced
to `df84818` (owner-added SIGKILL/multi-process tests only). This branch is a
research record and does not modify PR #594.

## Summary

- The PR #598 R3 result (24 messages, 1/2/4/8 consumers, one worker claims all
  24, wall 113 -> 709 ms) is a **harness/scheduling artifact**, not queue
  unfairness:
  - R3 `wall_ms` starts before `Popen`; `spawn_ready` grows from about 105 ms
    (1 consumer) to about 815 ms (8 consumers) on one pinned CPU at nice 19.
  - Measured from a shared monotonic barrier release, zero-work eager drains
    stay short across consumer counts (24-29 ms at 1 consumer; 25-126 ms at 8
    consumers in 3 repeats). The exit tail grows because losers wake, observe
    an empty queue, and exit.
  - With no per-task work, an eager claim/ack loop can drain a preloaded batch
    before another worker's first claim; single-flight, FIFO, and exactly-once
    delivery still hold (duplicates = 0).
- A **real write-retry/backoff fairness defect** was demonstrated under
  nontrivial per-task work:
  - `BEGIN IMMEDIATE` relied on SQLite's default busy handler, which sleeps
    `1, 2, 5, 10, 15, 20, 25, 50, 100 ms`. Under contention waiting workers
    can sleep through many short free windows while an eager worker
    re-enters; on lambda10 node-local ext4, workers received 0 tasks and lock
    waits reached 461 ms in the final 8-repeat baseline run.
  - PR #594 `f3dc915` replaces that wait with a bounded, jittered
    0.5-2 ms Python retry loop in `_begin_immediate`, still bounded by
    `busy_timeout_ms` in monotonic time, retrying only locked/busy errors from
    `BEGIN IMMEDIATE`. Non-lock errors, zero timeout, `_connect` WAL switch,
    and all mailbox invariants are unchanged.
  - On the same 5 ms/task cells (8 repeats per consumer count), every worker
    participates in every repeat (0/64 zero-task workers at 8 consumers,
    versus 33/64 before; 0/32 vs 4/32 at 4 consumers), with FIFO order and
    zero duplicates preserved. This is a reduced-convoy participation
    improvement observed on node-local ext4, not a strict fairness guarantee.

## Changed behavior in PR #594 `f3dc915`

- `src/mansio_v1/mailbox.py`: `_begin_immediate` retries `BEGIN IMMEDIATE`
  on `locked`/`busy` with a 0.5-2 ms jittered delay until monotonic
  `busy_timeout_ms` budget; connections set `PRAGMA busy_timeout = 0` after
  `_connect`'s WAL switch.
- `tests/test_mailbox.py`: 9 new deterministic tests (38 total at `f3dc915`):
  - synchronized multi-worker in-flight claims with nontrivial blocked work
    and FIFO order verified by an atomic clock;
  - synchronized eager-drain single-flight/exactly-once with 4 workers and 20
    messages (distribution intentionally not asserted);
  - lease renewal while another worker claims the next message;
  - expired-claim head requeue and bounded dead-lettering (max_attempts=3);
  - short bounded lock retry, retry budget exhaustion, non-lock error
    propagation, zero timeout, and real lock held at zero budget.
- `docs/mailbox.md`: concurrency retry/backoff and test coverage notes.

Verification of the fix (all `已验证` on the exact committed tree):
- `python3 -m pytest tests -q`: 38 passed locally and on lambda10
  (python 3.12.16, sqlite 3.54.1); repeated 5x locally.
- `ruff check --no-cache src tests`: all checks passed.
- R0-R3 experiment scripts against committed `f3dc915` on lambda10:
  R0 14/14, R1 8/8, R2 6/6, R3 6/6 (results `r0-f3dc915.json` ..
  `r3-f3dc915.json`).

## Fairness probe

Script: `fairness_probe.py` (stdlib only; SHA-256
`22ad61fd3cb23ad3090b64595b26179d8ad689272020a212da061ccc814fb71c`,
recorded in every result JSON; earlier `cd4a4d68...` was the
pre-publication-normalization hash). Parent prepares a fresh SQLite WAL database
per trial, spawns `N` worker processes, releases them at a shared monotonic
target written to a start file, and separates:
`spawn_ready` (Popen + Python startup + Mailbox open + ready marker),
`barrier_window` (250 ms), `release_to_last_ack`, `tail_after_last_ack`, and
`wall_total_spawn_to_exit`. Each worker reports claimed/acked counts,
claim/ack latency, `BEGIN IMMEDIATE` wait time (from first attempt to
acquired), transaction hold time, begin-attempt count, CPU, and RSS. FIFO is
checked from transaction serialization order (`tx_acquired_ns`). Model work
calls `inkling-2-small` per claimed task and records usage and latency.

Each result JSON records `source_commit`, `source_dirty`, `script_sha256`,
and `started_at`/`finished_at`; path fields were normalized to
`$MANSIO_SHARED_ROOT`, `$MANSIO_LOCAL_ACTIVE`, and `$HOME` when copied here.
The probe was run with explicit `--src`, `--active-root`, and `--out`
arguments; the committed script's `--active-root` default reads
`MANSIO_LOCAL_ACTIVE`.

Workers were run on lambda10 with `taskset -c 0`, `nice -n 19`, and
`ulimit -t 120 -v 2097152 -n 256 -f 65536`; live SQLite/WAL stayed under the
node-local ext4 active directory. These are bounded fixed-work trials, not
load/stress benchmarks. The shared host showed occasional scheduling noise
(spawn outliers up to 2.9 s in the baseline work run); sample sizes are small
(3 repeats for zero-work, 8 repeats for work, 2 repeats for model cells) and
results are labelled as observed on lambda10 node-local ext4 only.
Site-owner policy/quota confirmation remains `未确认`.

### Zero-work eager drain (PR #594 `f3dc915`)

`probe-repro-f3dc915.json`: 24 messages, 3 repeats per consumer count, 12
trials, `--work-mode none`.

| consumers | spawn_ready ms | release_to_last_ack ms | tail_after_last_ack ms | zero-task workers | duplicates |
|---:|---:|---:|---:|---:|---:|
| 1 | 104-150 | 24-29 | 15-17 | 0/3 | 0 |
| 2 | 195-198 | 25-25 | 30-30 | 3/6 | 0 |
| 4 | 401-413 | 25-41 | 64-68 | 9/12 | 0 |
| 8 | 898-983 | 43-126 | 141-148 | 21/24 | 0 |

All 12 trials: FIFO true, `acked_all_messages_once` true, one worker acked 24.

### 5 ms/task work: baseline vs fix

`probe-work5-baseline-754e348.json` (base `754e348`, 8 repeats) and
`probe-work5-f3dc915.json` (fix `f3dc915`, 8 repeats): 24 messages, 5 ms
sleep work per task outside the transaction, 32 trials each.

| consumers | tree | zero-task workers | per-worker acked range | drain ms | tx begin retries | max lock wait ms | duplicates |
|---:|---|---:|---|---:|---:|---:|---:|
| 1 | base | 0/8 | 24 | 156-269 | 0 | 0.0 | 0 |
| 1 | fix | 0/8 | 24 | 164-239 | 0 | 0.1 | 0 |
| 2 | base | 0/16 | 11-13 | 89-289 | 0 | 100.1 | 0 |
| 2 | fix | 0/16 | 12 | 89-93 | 23 | 2.9 | 0 |
| 4 | base | 4/32 | 0-13 | 78-360 | 0 | 282.5 | 0 |
| 4 | fix | 0/32 | 5-7 | 69-81 | 107 | 20.4 | 0 |
| 8 | base | 33/64 | 0-12 | 79-485 | 0 | 461.2 | 0 |
| 8 | fix | 0/64 | 1-5 | 92-115 | 196 | 66.9 | 0 |

All 64 trials: FIFO true, `acked_all_messages_once` true, zero duplicates,
all messages acked once at attempt 1/fence 1. `tx begin retries` counts
transactions whose `BEGIN IMMEDIATE` needed more than one attempt. Baseline
lock waits and drain tails were amplified by shared-host noise in some
repeats; the fix's participation result held across all 8 repeats.

## Model-assisted coordination trials (`inkling-2-small`)

Model: `inkling-2-small` via the existing lambda10 user tunnel to
`rosetta-gateway.invalid` (`POST /v1/chat/completions`, `max_tokens=64`,
`temperature=0`). Each message body is a tiny arithmetic prompt; the worker
calls the model after claiming and before acking.

Committed run on `f3dc915` (`probe-model-f3dc915.json`, 8 messages, 2 repeats
per consumer count, 48 calls, 48/48 expected answers, 0 errors):

| consumers | per-worker acked | drain ms | model latency p50/p95 ms | tokens prompt/completion/total (reasoning) per trial |
|---:|---|---:|---|---|
| 1 | [8] (x2) | 7759-8292 | 894-926 / 1196-1330 | 216/255/471 (191) each |
| 4 | [2,2,2,2] (x2) | 2224-2239 | 1042-1089 / 1144-1171 | 216/257-258/473-474 (193-194) each |
| 8 | [1,1,1,1,1,1,1,1] (x2) | 1373-1408 | 1216-1233 / 1301-1328 | 216/258-260/474-476 (194-196) each |

- 48/48 calls HTTP 200, finish_reason `stop`, 0 errors; every trial FIFO
  true, `acked_all_messages_once` true, duplicates 0.
- Committed run usage: prompt 1296, completion 1543, total 2839, reasoning
  1159 tokens.
- Exploratory prototype run (removed from results; superseded by the fixed
  harness): 24 calls, prompt 648, completion 770, total 1418, reasoning 578
  tokens, 24/24 correct answers.
- All model calls executed during this investigation across committed,
  exploratory, and superseded rerun markers: 168 calls, 0 errors, 168/168
  exact expected answers, prompt 4536, completion 5388, total 9924, reasoning
  4044 tokens.
- Cost: `usd = null`; the rosetta gateway `/v1/models` publishes no price and
  no cost field, and the model is served by local upstream provider ids (omitted)
  providers. Token usage and latency are recorded; no USD cost is invented.

## Publication normalization

After the runs, internal gateway hostnames, tunnel endpoints, and upstream provider identifiers in `research/fairness/` were replaced with placeholders (`rosetta-gateway.invalid`, `local-tunnel`, `upstream-provider-*`) for the public repository. The committed `fairness_probe.py` now reads those values from `MANSIO_ROSETTA_*` environment variables; every result JSON's `script_sha256` was updated to the normalized committed script. Measurements are unchanged.

## Files

- `fairness_probe.py`: bounded coordination/fairness probe (worker + parent).
- `results/probe-repro-f3dc915.json`: zero-work eager drain, committed fix.
- `results/probe-work5-baseline-754e348.json`: 5 ms work baseline `754e348`.
- `results/probe-work5-f3dc915.json`: 5 ms work committed fix `f3dc915`.
- `results/probe-model-f3dc915.json`: model-assisted trials `f3dc915`
  (48 calls).
- `results/r0-f3dc915.json` .. `results/r3-f3dc915.json`: R0-R3 harness output
  against committed `f3dc915`.
