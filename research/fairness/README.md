# v1 mailbox fairness diagnosis and model-assisted coordination trials

Date: 2026-12-19
Scope: Mansio v1 minimal-core mailbox, PR #594 (`v1/minimal-core`).
Fix commit on PR #594: `f3dc915` (on top of `754e348`).
This branch is a research record; it does not modify PR #594 beyond that commit.

## Summary

- The PR #598 R3 result (24 messages, 1/2/4/8 consumers, one worker claims all
  24, wall 113 -> 709 ms) is a **harness/scheduling artifact**, not queue
  unfairness:
  - R3 `wall_ms` starts before `Popen`; `spawn_ready` grows from about 105 ms
    (1 consumer) to about 815 ms (8 consumers) on one pinned CPU at nice 19.
  - Measured from a shared monotonic barrier release, drain time stays flat:
    22-33 ms for zero-work eager drains at all consumer counts. The exit tail
    grows because losers wake, observe an empty queue, and exit.
  - With no per-task work, an eager claim/ack loop can drain a preloaded batch
    before another worker's first claim; single-flight, FIFO, and exactly-once
    delivery still hold (duplicates = 0).
- A **real write-retry/backoff fairness defect** was demonstrated under
  nontrivial per-task work:
  - `Begin IMMEDIATE` relied on SQLite's default busy handler, which sleeps
    `1, 2, 5, 10, 15, 20, 25, 50, 100 ms`. Under contention waiting workers
    can sleep through many short free windows while an eager worker
    re-enters; on lambda10 node-local ext4, workers received 0 tasks and lock
    waits reached 115 ms.
  - PR #594 `f3dc915` replaces that wait with a bounded, jittered
    0.5-2 ms Python retry loop in `_begin_immediate`, still bounded by
    `busy_timeout_ms` in monotonic time, retrying only locked/busy errors from
    `BEGIN IMMEDIATE`. Non-lock errors, zero timeout, `_connect` WAL switch,
    and all mailbox invariants are unchanged.
  - On the same 5 ms/task cells, every worker participates in every repeat
    (0/40 zero-task workers at 8 consumers, versus 11/24 before), with FIFO
    order and zero duplicates preserved. This is a reduced-convoy
    participation improvement observed on node-local ext4, not a strict
    fairness guarantee.

## Changed behavior in PR #594 `f3dc915`

- `src/mansio_v1/mailbox.py`: `_begin_immediate` retries `BEGIN IMMEDIATE`
  on `locked`/`busy` with a 0.5-2 ms jittered delay until monotonic
  `busy_timeout_ms` budget; connections set `PRAGMA busy_timeout = 0` after
  `_connect`'s WAL switch.
- `tests/test_mailbox.py`: 9 new deterministic tests (38 total):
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
- `python3 -m pytest tests -q`: 38 passed (repeated 5x before final test
  addition; final run 38 passed).
- `ruff check --no-cache src tests`: all checks passed.
- R0-R3 experiment scripts against committed `f3dc915` on lambda10:
  R0 14/14, R1 8/8, R2 6/6, R3 6/6 (results `r0-f3dc915.json` ..
  `r3-f3dc915.json`).

## Fairness probe

Script: `fairness_probe.py` (stdlib only). Parent prepares a fresh SQLite WAL
database per trial, spawns `N` worker processes, releases them at a shared
monotonic target written to a start file, and separates:
`spawn_ready` (Popen + Python startup + Mailbox open + ready marker),
`barrier_window` (250 ms), `release_to_last_ack`, `tail_after_last_ack`, and
`wall_total_spawn_to_exit`. Each worker reports claimed/acked counts,
claim/ack latency, `BEGIN IMMEDIATE` wait time (from first attempt to
acquired), transaction hold time, begin-attempt count, CPU, and RSS.
FIFO is checked from transaction serialization order (`tx_acquired_ns`).
Model work calls `inkling-2-small` per claimed task and records usage and
latency.

Workers were run on lambda10 with `taskset -c 0`, `nice -n 19`, and
`ulimit -t 120 -v 2097152 -n 256 -f 65536`; live SQLite/WAL stayed under the
node-local ext4 active directory. These are bounded fixed-work trials, not
load/stress benchmarks. Site-owner policy/quota confirmation remains
`未确认`; results are labelled as observed on lambda10 node-local ext4 only.

### Zero-work eager drain (PR #594 `f3dc915`)

`probe-repro-f3dc915.json`: 24 messages, 3 repeats per consumer count,
`--work-mode none`.

| consumers | spawn_ready ms | release_to_last_ack ms | tail_after_last_ack ms | zero-task workers |
|---:|---:|---:|---:|---:|
| 1 | 103-145 | 22-27 | 14-21 | 0/3 |
| 2 | 189-190 | 23-23 | 29-29 | 3/6 |
| 4 | 384-389 | 24-24 | 60-70 | 9/12 |
| 8 | 816-942 | 26-33 | 135-142 | 21/24 |

All trials: FIFO true, duplicates 0, one worker acked 24 per trial.

### 5 ms/task work: baseline vs fix

`probe-work5-proxy.json` (base `754e348`) and
`probe-work5-f3dc915.json` (fix `f3dc915`): 24 messages, 5 ms sleep work per
task outside the transaction, baseline 3 repeats / fix 5 repeats.

| consumers | tree | zero-task workers | per-worker acked range | drain ms | tx begin retries | max lock wait ms | duplicates |
|---:|---|---:|---|---:|---:|---:|---:|
| 1 | base | 0/3 | 24 | 171-172 | 0 | 0.1 | 0 |
| 1 | fix | 0/5 | 24 | 157-265 | 0 | 0.1 | 0 |
| 2 | base | 0/6 | 12 | 89-93 | 0 | 3.2 | 0 |
| 2 | fix | 0/10 | 12 | 82-91 | 12 | 2.7 | 0 |
| 4 | base | 0/12 | 3-8 | 82-90 | 0 | 34.3 | 0 |
| 4 | fix | 0/20 | 5-7 | 70-78 | 79 | 16.5 | 0 |
| 8 | base | 11/24 | 0-8 | 73-107 | 0 | 115.1 | 0 |
| 8 | fix | 0/40 | 1-4 | 91-116 | 123 | 72.2 | 0 |

All trials: FIFO true, zero duplicates, all messages acked once at
attempt 1/fence 1. `tx begin retries` counts transactions whose
`BEGIN IMMEDIATE` needed more than one attempt.

## Model-assisted coordination trials (`inkling-2-small`)

Model: `inkling-2-small` via the existing lambda10 user tunnel to
`rosetta.service.oaklight.top` (`POST /v1/chat/completions`, `max_tokens=64`,
`temperature=0`). Each message body is a tiny arithmetic prompt; the worker
calls the model after claiming and before acking.

Final committed-tree run (`probe-model-f3dc915.json`, 8 messages, 2 repeats
per consumer count, 48 calls, 0 errors):

| consumers | per-worker acked | drain ms | model latency p50/p95 ms (per trial) | tokens prompt/completion/total (reasoning) |
|---:|---|---:|---|---|
| 1 | [8] (x2) | 6499-6645 | 787-801 / 856-890 | 216/255/471 (191) each |
| 4 | [2,2,2,2] (x2) | 2047-6710 | 981-1023 / 1079-5709 | 216/253-256/469-472 (189-192) each |
| 8 | [1,1,1,1,1,1,1,1] (x2) | 1303-1771 | 1192-1239 / 1236-1718 | 216/257-262/473-478 (193-198) each |

- 48/48 calls HTTP 200, finish_reason `stop`, zero errors; per trial all
  messages acked once, FIFO true, duplicates 0.
- Final run usage: prompt 1296, completion 1538, total 2834, reasoning 1154
  tokens. Latency range includes provider-side variability (one 5.7 s call).
- Exploratory proto run (`probe-model-proto.json`, 24 calls): prompt 648,
  completion 770, total 1418, reasoning 578; all invariants held.
- Combined across both runs: 72 calls, 72/72 exact arithmetic answer matches
  (derived from worker markers; the `answered_12` field in result JSON is a
  legacy content-prefix count, not a correctness metric), 0 errors, 4252
  total tokens (1944 prompt, 2308 completion, 1732 reasoning).
- Cost: `usd = null`; the rosetta gateway `/v1/models` publishes no price and
  no cost field, and the model is served by local `alcf-minerva`/`alcf-tara`
  providers. Token usage and latency are recorded; no USD cost is invented.

## Files

- `fairness_probe.py`: bounded coordination/fairness probe (worker + parent).
- `results/probe-repro-f3dc915.json`: zero-work eager drain, committed fix.
- `results/probe-work5-proxy.json`: 5 ms work baseline `754e348` (3 repeats).
- `results/probe-work5-f3dc915.json`: 5 ms work committed fix (5 repeats).
- `results/probe-model-f3dc915.json`: final model-assisted trials (48 calls).
- `results/probe-model-proto.json`: exploratory model-assisted trials (24 calls).
- `results/r0-f3dc915.json` .. `results/r3-f3dc915.json`: R0-R3 harness output
  against committed `f3dc915`.

Path fields in copied result JSON were normalized to `$MANSIO_SHARED_ROOT`,
`$MANSIO_LOCAL_ACTIVE`, and `$HOME`; the probe was run with explicit
`--active-root`, `--src`, and `--out` arguments, and the committed script
default for `--active-root` is the `MANSIO_LOCAL_ACTIVE` environment
placeholder.
