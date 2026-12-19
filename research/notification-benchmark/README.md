# P1 Notification Benchmark (isolated Mansio worktree)

**Status: 已完成 (harness, results, interpretation); 已验证 (harness checks and all listed runs); 未验证 (no LLM turns, no NATS/Maildir, long-poll is an isolated prototype, adapter host CLIs are stubbed as stated below).**

Branch: `research/notification-benchmark-20261218` (isolated git worktree of
Mansio `master` at `c420374`). Nothing under `packages/` is modified; the
baseline experiment directory `/home/pding/experiments/mansio-mailbox-exp` is
read-only reference and was not edited. No LLM call is made by any default
harness run.

## What was compared

Four notification strategies for a per-agent queue mailbox
(`mbx:<index>`, registered custom prefix, queue stream) on a real Mansio
server (`SQLiteBackend -> Bus -> TokenStore -> HttpAdapter`) with 1, 100 and
1000 synthetic agents:

| Strategy | Mechanism | Idle target (1 agent) |
|---|---|---:|
| `fixed` | `GET /v1/query` every 200 ms, pull subscription cursor advanced on hit | 5.0 empty polls/s |
| `adaptive` | same query, exponential backoff on empty (`200 ms` base, x2, `1 s` cap), reset on hit | 1.0 empty poll/s steady state |
| `longpoll` | bounded long-poll `GET /v1/query-wait?...&wait_seconds=5` (isolated prototype) | 0.2 empty cycles/s |
| `sse` | persistent `GET /v1/subscribe` used only as a hint; claim/process/ACK on the queue at the safe point | 0 |

All arms share the same queue delivery contract after detection: wait for the
next safe point (`idle` immediately; `busy` at the end of a synthetic 300 ms
turn), claim the message with a lease, simulate fixed 5 ms processing, and
send an explicit `POST /v1/queue/ack`. The harness records separately:

- `persist_ts`: server message timestamp (set in `Bus.publish`);
- `notify_ts`: wire observation (query/long-poll response or SSE event);
- `detect_ts`: after the pull cursor `advance` commit for pull/long-poll arms
  (matching `AgentDelivery.pull`, which commits before returning messages);
  equal to `notify_ts` for SSE;
- `safe_point_ts`: `max(detect_ts, busy_until)` (earliest safe point at or
  after detection);
- `delivery_ts`: handoff to the runtime processor at the safe point;
- `processed_ts`: after claim + 5 ms synthetic work;
- `ack_ts`: after the explicit queue ACK response.

Safe-point vocabulary follows the runtime audit (`S0` idle, `S1` turn
boundary, `S2` mid-turn steer, `S3` never). This benchmark never delivers at
S2/S3; busy turns model S1 turn boundaries. Enqueue/wake is never reported as
processed ACK.

## Environment and local-load limits

- Host: `pding-x1`, Intel Core Ultra 7 155H, 22 logical CPUs, 30 GiB RAM,
  Linux 7.3.8-arch1-1; Python 3.10.20 (conda env `mansio`), Node v22.22.3,
  SQLite 3.53.0.
- No third-party runtime dependencies; harness uses the vendored
  `AsyncClient` and `AsyncSSEClient` from `mansio-client`.
- Server process pinned to cores **20–21** and niced +5; client/driver process
  pinned to cores **18–19** and niced +5 (`os.sched_setaffinity`). Remaining
  18 logical CPUs are left for the desktop; no GPU or LLM API is used.
- Idle window 2.5 s for fixed/adaptive/SSE (5.5 s for long-poll so its 5 s
  bound is observed at least once); 1000-agent rounds have a bounded publish
  phase and a 30 s round budget; all scenarios tear down their server.
- Workload samples: 1 agent -> 20 idle + 10 busy rounds (30 messages);
  100 agents -> 2 idle + 2 busy rounds (400 messages); 1000 agents -> 1 idle
  + 1 busy round (2000 target messages; publish timeouts under saturation are
  recorded, not hidden). Publishing is staggered up to 150 ms across agents
  and concurrency-limited to 32 to avoid an artificial synchronized burst.

### Auth profiles

The production token path is part of a Mansio request. Two profiles are
measured:

- `real`: unmodified `TokenStore` validation (`has_tokens` COUNT(*), full
  scan of the tokens table with a constant-time comparison per row, and an
  `UPDATE tokens SET last_used_at` commit on every authenticated request).
- `fast`: benchmark-only in-memory validation cache installed by
  `bench_server.py --auth-fastpath` (same `TokenValidation`/`Principal`
  semantics for the immutable seeded token table, no per-request DB scan/write).
  It is not product code; it isolates notification transport cost from the
  O(tokens) auth path. `auth_microbench.py` quantifies the difference directly.

## Baseline relation (`mansio-mailbox-exp`)

`/home/pding/experiments/mansio-mailbox-exp` was read and used for its
problem framing and metric definitions: per-agent mailbox, fixed 200 ms
polling, atomic claim, separate `detected_at` / `processed_at` / `acked_at`,
and explicit `processed -> ACK` accounting. Its measured baseline (3 Docker
agents, real headless Claude calls) reported persist -> detect 0.203-0.249 s,
persist -> ACK 7.6-8.6 s (dominated by 6-18 s LLM turns), processed -> ACK
0.013-0.017 s, and ~$0.39 total model cost for the run. This harness keeps the
same metric separation but avoids LLM cost and exercises Mansio's own server
and runtime adapter code paths. The baseline directory's files keep their
2026-12-18 13:10 -0600 timestamps and were not modified.

## Reproduce

Run from this worktree with a Python >= 3.10 (on this host
`/data/pding/miniforge3/envs/mansio/bin/python`); `_bootstrap.py` prepends the
worktree's three package `src` directories so the installed editable package
pointing at another checkout is not used.

```bash
PYTHON=/data/pding/miniforge3/envs/mansio/bin/python
./research/notification-benchmark/reproduce.sh fast       # ~5.5 min
./research/notification-benchmark/reproduce.sh real       # production auth
./research/notification-benchmark/reproduce.sh reconnect  # ~10 s
./research/notification-benchmark/reproduce.sh adapters   # ~1 min
PYTHON=$PYTHON $PYTHON research/notification-benchmark/auth_microbench.py
$PYTHON research/notification-benchmark/summarize.py
```

Unit tests for harness helpers:

```bash
$PYTHON -m pytest research/notification-benchmark/tests/test_harness.py -q
```

Long-poll API isolation is documented in `LONGPOLL_API.md`: the only added
server endpoint is `GET /v1/query-wait` registered by `longpoll.py` on the
benchmark server's app, enabled only by `bench_server.py --enable-longpoll`.

## Files

- `bench_server.py` — real Bus/SQLite/TokenStore/HttpAdapter composition plus
  request counters (`/bench/stats`) and optional auth fast path / long-poll.
- `longpoll.py` — isolated bounded long-poll prototype.
- `seed.py` — per-agent queue mailboxes, registered prefix, tokens.
- `sim.py` — async synthetic agents for the four strategies.
- `run_benchmark.py` — scenario driver, CPU/RSS sampling, latency summaries.
- `reconnect.py` — outage/reconnect and lost-notification checks.
- `adapters_bench.py` — actual runtime adapter code paths (no LLM turns).
- `auth_microbench.py` — empty-query throughput under production vs cached auth.
- `summarize.py` — JSON -> Markdown tables.
- `results/` — per-scenario JSON, summaries, tables, run logs.
- `LONGPOLL_API.md` — isolated long-poll API contract and core-change list.

## Results

All harness runs listed below exited 0. Latencies are milliseconds; percentile columns are p50/p95/p99 (nearest-rank); `measured / theoretical` empty polls/s per agent comes from a 2.5 s idle window (5.5 s for long-poll so its 5 s bound is observed). `published` is the number of messages a round actually persisted; `samples`/`acked` are observed processed-and-ACKed messages; `persist→detect` for pull/long-poll includes the subscription cursor `advance` commit. Full JSON is in `results/`; `results/tables.md` is generated by `summarize.py`.

### Synthetic strategies — auth_profile=fast

| strategy | agents | published | samples | acked | persist→detect idle p50/p95/p99 ms | persist→detect busy p50/p95/p99 ms | safe-point→delivery p50/p95/p99 ms | persist→processed p50/p95/p99 ms | processed→ACK p50/p95/p99 ms | empty polls/s/agent (meas/theory) | srv CPU % | srv peak RSS MiB | client peak RSS MiB |
|---|---:|---:|---:|---:|---|---|---|---|---|---|---:|---:|---:|
| fixed | 1 | 30 | 30 | 30 | 116.6/169.5/176.7 | 96.6/97.4/97.4 | 0.1/1.9/2.1 | 139.1/310.6/310.7 | 3.2/3.4/3.9 | 4.80 / 5.00 | 4.39 | 44.8 | 27.2 |
| adaptive | 1 | 30 | 30 | 30 | 120.8/765.9/769.5 | 95.7/299.2/299.2 | 0.0/1.0/1.1 | 306.1/774.4/777.9 | 3.1/3.6/3.7 | 1.20 / 1.00 | 3.12 | 44.8 | 27.4 |
| longpoll | 1 | 30 | 30 | 30 | 6.8/7.2/7.5 | 7.0/7.3/7.3 | 0.3/2.5/2.5 | 16.8/309.4/309.5 | 2.7/4.2/4.3 | 0.18 / 0.20 | 3.21 | 44.8 | 27.6 |
| sse | 1 | 30 | 30 | 30 | 2.0/2.2/2.2 | 2.0/2.2/2.2 | 0.1/2.4/2.6 | 11.2/309.7/309.8 | 3.5/4.4/4.6 | 0.00 / 0.00 | 2.79 | 44.8 | 27.6 |
| fixed | 100 | 400 | 400 | 400 | 322.1/500.8/531.4 | 348.1/528.0/546.0 | 0.0/0.3/1.0 | 499.0/665.1/687.0 | 138.7/186.9/194.3 | 4.72 / 5.00 | 100.02 | 46.3 | 31.2 |
| adaptive | 100 | 400 | 400 | 400 | 445.7/756.8/1026.9 | 449.8/819.1/872.6 | 0.0/0.6/1.0 | 579.1/879.1/1028.5 | 74.1/174.6/190.9 | 1.11 / 1.00 | 69.41 | 46.0 | 31.5 |
| longpoll | 100 | 400 | 400 | 400 | 259.9/332.0/349.4 | 229.3/369.2/411.0 | 0.2/0.7/1.0 | 452.6/528.9/561.0 | 131.4/189.5/212.5 | 0.18 / 0.20 | 45.06 | 47.3 | 33.9 |
| sse | 100 | 400 | 400 | 400 | 21.4/48.0/58.8 | 2.4/14.6/21.2 | 0.1/0.9/1.1 | 234.2/376.4/389.9 | 52.7/121.3/133.8 | 0.00 / 0.00 | 46.15 | 46.8 | 36.8 |
| fixed | 1000 | 975 | 902 | 902 | 2546.3/3829.1/4297.2 | 3019.1/3953.9/4370.5 | 0.0/0.1/0.2 | 4600.5/5902.7/6332.4 | 1877.9/2167.3/2228.7 | 0.66 / 5.00 | 112.38 | 70.4 | 57.6 |
| adaptive | 1000 | 1310 | 1221 | 1221 | 2524.6/3720.7/4077.7 | 2637.7/3809.9/4177.7 | 0.0/0.1/0.3 | 3982.0/5283.6/5741.0 | 1391.2/1672.3/1796.6 | 0.65 / 1.00 | 112.84 | 65.8 | 63.0 |
| longpoll | 1000 | 2000 | 2000 | 2000 | 600.6/995.2/1172.7 | 820.7/963.9/995.2 | 0.2/0.3/1.0 | 1158.7/1516.3/1675.3 | 405.7/570.9/659.3 | 0.18 / 0.20 | 99.15 | 69.6 | 63.1 |
| sse | 1000 | 2000 | 2000 | 2000 | 33.2/62.6/77.3 | 26.5/52.6/66.5 | 0.1/1.0/1.2 | 293.4/517.7/590.4 | 168.1/294.9/358.2 | 0.00 / 0.00 | 94.11 | 73.7 | 68.1 |

#### Phase detail — auth_profile=fast

| strategy | agents | wait → notify (wire) ms | wait → detect (after cursor commit) ms | detect → safe point ms | safe point → delivery ms | persist → delivery ms | persist → ACK ms |
|---|---:|---|---|---|---|---|---|
| fixed | 1 | 93.6/165.6/172.8 | 97.4/169.5/176.7 | 0.0/200.6/202.3 | 0.1/1.9/2.1 | 130.5/298.6/298.6 | 142.3/314.1/314.3 |
| adaptive | 1 | 117.6/762.2/765.6 | 120.8/765.9/769.5 | 0.0/202.6/202.8 | 0.0/1.0/1.1 | 297.0/765.9/769.5 | 309.3/777.6/781.0 |
| longpoll | 1 | 3.7/3.8/3.8 | 7.0/7.3/7.5 | 0.0/290.1/291.0 | 0.3/2.5/2.5 | 7.3/299.1/299.2 | 19.5/313.5/313.7 |
| sse | 1 | 2.0/2.2/2.2 | 2.0/2.2/2.2 | 0.0/294.9/295.0 | 0.1/2.4/2.6 | 2.2/299.1/299.2 | 14.7/314.1/314.1 |
| fixed | 100 | 208.8/372.8/398.9 | 337.0/504.7/543.0 | 0.0/52.2/204.9 | 0.0/0.3/1.0 | 337.1/504.8/543.0 | 631.3/789.0/826.0 |
| adaptive | 100 | 361.9/787.4/973.8 | 448.9/813.8/988.2 | 0.0/153.4/259.4 | 0.0/0.6/1.0 | 449.0/813.8/988.2 | 683.2/948.6/1078.5 |
| longpoll | 100 | 127.5/188.1/219.7 | 251.7/354.3/391.2 | 0.0/252.1/283.3 | 0.2/0.7/1.0 | 281.7/354.6/391.4 | 577.9/685.5/712.9 |
| sse | 100 | 7.7/38.7/56.7 | 7.7/38.7/56.7 | 0.0/297.0/297.4 | 0.1/0.9/1.1 | 65.7/298.7/299.2 | 312.1/431.3/444.2 |
| fixed | 1000 | 1028.9/1995.4/2215.1 | 2785.8/3884.2/4312.4 | 0.0/0.0/0.0 | 0.0/0.1/0.2 | 2785.8/3884.2/4312.5 | 6521.4/7899.6/8263.0 |
| adaptive | 1000 | 1212.5/2328.2/2547.6 | 2555.0/3748.9/4127.9 | 0.0/0.0/0.0 | 0.0/0.1/0.3 | 2555.0/3748.9/4128.0 | 5387.3/6782.4/7229.0 |
| longpoll | 1000 | 329.5/473.0/587.9 | 739.1/972.6/1115.7 | 0.0/0.0/0.0 | 0.2/0.3/1.0 | 739.3/972.8/1115.9 | 1553.9/2005.6/2172.6 |
| sse | 1000 | 29.5/58.9/76.8 | 29.5/58.9/76.8 | 0.0/269.1/293.8 | 0.1/1.0/1.2 | 61.7/283.8/297.0 | 471.7/792.9/879.8 |

### Synthetic strategies — auth_profile=real

| strategy | agents | published | samples | acked | persist→detect idle p50/p95/p99 ms | persist→detect busy p50/p95/p99 ms | safe-point→delivery p50/p95/p99 ms | persist→processed p50/p95/p99 ms | processed→ACK p50/p95/p99 ms | empty polls/s/agent (meas/theory) | srv CPU % | srv peak RSS MiB | client peak RSS MiB |
|---|---:|---:|---:|---:|---|---|---|---|---|---|---:|---:|---:|
| fixed | 1 | 30 | 30 | 30 | 115.6/172.2/176.5 | 96.8/100.1/100.1 | 0.1/2.1/2.1 | 140.4/311.2/311.8 | 3.3/4.6/4.7 | 4.80 / 5.00 | 4.8 | 44.7 | 27.3 |
| adaptive | 1 | 30 | 30 | 30 | 120.0/767.8/772.1 | 94.3/299.1/299.1 | 0.1/0.8/0.9 | 305.6/776.7/780.9 | 3.3/3.5/3.6 | 1.20 / 1.00 | 3.39 | 44.7 | 27.5 |
| longpoll | 1 | 30 | 30 | 30 | 7.1/7.5/8.1 | 7.1/9.1/9.1 | 0.3/2.5/3.2 | 17.0/309.9/310.5 | 2.9/4.5/4.6 | 0.18 / 0.20 | 3.4 | 44.8 | 27.7 |
| sse | 1 | 30 | 30 | 30 | 2.0/2.2/2.2 | 2.1/2.3/2.3 | 0.1/2.5/2.6 | 11.7/309.2/309.4 | 3.7/4.5/4.6 | 0.00 / 0.00 | 2.95 | 44.7 | 27.7 |
| fixed | 100 | 400 | 400 | 400 | 645.4/900.8/971.6 | 658.2/916.3/983.7 | 0.0/0.0/0.1 | 1024.8/1293.8/1364.0 | 341.6/420.8/443.8 | 2.89 / 5.00 | 132.84 | 47.9 | 31.5 |
| adaptive | 100 | 400 | 400 | 400 | 876.3/1403.0/1551.0 | 808.3/1344.8/1415.2 | 0.0/0.0/0.7 | 1129.0/1609.9/1689.3 | 253.3/331.8/349.1 | 1.14 / 1.00 | 109.08 | 47.6 | 33.3 |
| longpoll | 100 | 400 | 400 | 400 | 507.0/599.6/617.3 | 489.8/594.5/620.6 | 0.2/0.4/0.9 | 774.9/914.7/954.1 | 239.3/341.5/370.5 | 0.18 / 0.20 | 72.13 | 48.5 | 35.9 |
| sse | 100 | 400 | 400 | 400 | 31.2/72.1/108.4 | 14.8/57.5/80.6 | 0.1/1.0/1.1 | 363.7/527.1/551.4 | 188.9/275.7/309.7 | 0.00 / 0.00 | 73.12 | 48.8 | 38.7 |
| fixed | 1000 | 2000 | 0 | 0 | - | - | - | - | - | 0.00 / 5.00 | 89.18 | 77.5 | 51.6 |
| adaptive | 1000 | 2000 | 0 | 0 | - | - | - | - | - | 0.00 / 1.00 | 85.78 | 77.2 | 54.5 |
| longpoll | 1000 | 2000 | 0 | 0 | - | - | - | - | - | 0.00 / 0.20 | 89.54 | 78.5 | 54.5 |
| sse | 1000 | 836 | 810 | 810 | 21.3/172.8/447.6 | 25.8/97.1/405.9 | 0.1/0.1/0.2 | 2225.3/2982.5/3403.2 | 2218.9/2952.7/3315.5 | 0.00 / 0.00 | 155.5 | 89.6 | 62.1 |

#### Phase detail — auth_profile=real

| strategy | agents | wait → notify (wire) ms | wait → detect (after cursor commit) ms | detect → safe point ms | safe point → delivery ms | persist → delivery ms | persist → ACK ms |
|---|---:|---|---|---|---|---|---|
| fixed | 1 | 94.1/168.3/172.8 | 98.5/172.2/176.5 | 0.0/200.4/201.7 | 0.1/2.1/2.1 | 131.5/298.3/298.5 | 143.6/314.8/314.8 |
| adaptive | 1 | 115.9/763.6/768.1 | 120.0/767.8/772.1 | 0.0/202.4/202.9 | 0.1/0.8/0.9 | 296.8/767.9/772.2 | 308.6/780.0/784.2 |
| longpoll | 1 | 3.6/3.7/3.8 | 7.1/8.1/9.1 | 0.0/289.5/290.0 | 0.3/2.5/3.2 | 7.5/298.7/299.2 | 19.9/314.3/315.0 |
| sse | 1 | 2.1/2.3/2.3 | 2.1/2.3/2.3 | 0.0/294.2/294.5 | 0.1/2.5/2.6 | 2.2/298.8/299.0 | 15.4/313.5/313.7 |
| fixed | 100 | 325.2/577.1/626.9 | 650.7/910.5/978.6 | 0.0/0.0/0.0 | 0.0/0.0/0.1 | 650.7/910.5/978.7 | 1337.3/1601.6/1666.9 |
| adaptive | 100 | 628.5/1202.2/1321.5 | 857.4/1377.2/1487.7 | 0.0/0.0/64.5 | 0.0/0.0/0.7 | 857.5/1377.2/1487.8 | 1377.7/1830.6/1886.5 |
| longpoll | 100 | 229.4/319.2/335.9 | 498.2/596.3/620.6 | 0.0/56.8/268.1 | 0.2/0.4/0.9 | 498.4/596.5/620.8 | 974.0/1157.7/1207.0 |
| sse | 100 | 23.4/67.1/97.9 | 23.4/67.1/97.9 | 0.0/294.7/296.5 | 0.1/1.0/1.1 | 134.9/296.8/298.5 | 541.9/742.1/760.3 |
| fixed | 1000 | - | - | - | - | - | - |
| adaptive | 1000 | - | - | - | - | - | - |
| longpoll | 1000 | - | - | - | - | - | - |
| sse | 1000 | 22.5/121.2/438.6 | 22.5/121.2/438.6 | 0.0/0.0/0.0 | 0.1/0.1/0.2 | 22.6/121.2/438.6 | 4482.9/5639.0/6121.6 |

### Auth profile comparison (fast vs real)

| strategy | agents | fast empty/s/agent | real empty/s/agent | fast persist→detect p50 ms | real persist→detect p50 ms | fast srv CPU % | real srv CPU % | fast acked/samples | real acked/samples |
|---|---:|---:|---:|---:|---:|---:|---:|---|---|
| fixed | 1 | 4.80 | 4.80 | 97.4 | 98.5 | 4.39 | 4.8 | 30/30 | 30/30 |
| adaptive | 1 | 1.20 | 1.20 | 120.8 | 120.0 | 3.12 | 3.39 | 30/30 | 30/30 |
| longpoll | 1 | 0.18 | 0.18 | 7.0 | 7.1 | 3.21 | 3.4 | 30/30 | 30/30 |
| sse | 1 | 0.00 | 0.00 | 2.0 | 2.1 | 2.79 | 2.95 | 30/30 | 30/30 |
| fixed | 100 | 4.72 | 2.89 | 337.0 | 650.7 | 100.02 | 132.84 | 400/400 | 400/400 |
| adaptive | 100 | 1.11 | 1.14 | 448.9 | 857.4 | 69.41 | 109.08 | 400/400 | 400/400 |
| longpoll | 100 | 0.18 | 0.18 | 251.7 | 498.2 | 45.06 | 72.13 | 400/400 | 400/400 |
| sse | 100 | 0.00 | 0.00 | 7.7 | 23.4 | 46.15 | 73.12 | 400/400 | 400/400 |
| fixed | 1000 | 0.66 | 0.00 | 2785.8 | - | 112.38 | 89.18 | 902/902 | 0/0 |
| adaptive | 1000 | 0.65 | 0.00 | 2555.0 | - | 112.84 | 85.78 | 1221/1221 | 0/0 |
| longpoll | 1000 | 0.18 | 0.00 | 739.1 | - | 99.15 | 89.54 | 2000/2000 | 0/0 |
| sse | 1000 | 0.00 | 0.00 | 29.5 | 22.5 | 94.11 | 155.5 | 2000/2000 | 810/810 |

### Auth cost microbenchmark (empty GET /v1/query, 100 concurrent)

| tokens | auth profile | seq rps | seq p50 ms | conc rps | conc p50/p95/p99 ms | server CPU % |
|---:|---|---:|---:|---:|---|---:|
| 1 | real | 1095.1 | 0.74 | 1115.5 | 79.8/125.0/135.3 | 133.7 |
| 1 | fast | 1040.3 | 0.76 | 1201.2 | 77.0/113.5/123.8 | 94.55 |
| 100 | real | 948.4 | 0.82 | 432.8 | 217.1/270.3/285.8 | 208.82 |
| 100 | fast | 978.4 | 1.05 | 1325.5 | 70.6/102.4/112.4 | 97.37 |
| 1000 | real | 544.4 | 1.61 | 49.3 | 1574.9/2749.5/2766.6 | 270.48 |
| 1000 | fast | 591.6 | 1.47 | 817.2 | 110.4/175.5/209.4 | 93.97 |

### Runtime adapters

| runtime / mechanism | safe_point_class | persist→detect p50/p95/p99 ms | safe_point→delivery p50/p95/p99 ms | processed/ACK definition | empty polls/s | srv CPU % / peak RSS MiB | reconnect/lost-notification | status / evidence |
|---|---|---|---|---|---|---|---|---|
| claude-code: mansio-agent poll --format claude (SessionStart hook) | S0/S1 | 112.4/112.4/112.4 | 120.9/123.9/123.9 | 5 ms synthetic work -> explicit /v1/queue/ack after wake/enqueue; wake/enqueue is not processed | - | 14.38 / 44.516 | not per-adapter; transport answers in Reconnect table | adapter code exercised; no LLM turn |
| claude-code: mansio-agent watch --format claude --interval 1.0 (Stop asyncRewake) | S1 | 96.3/103.7/103.7 | 105.2/111.8/111.8 | 5 ms synthetic work -> explicit /v1/queue/ack after wake/enqueue; wake/enqueue is not processed | 0.80/0.80/0.80 | 1.36 / 44.516 | not per-adapter; transport answers in Reconnect table | adapter code exercised; watcher wakes by exit 2, no LLM turn |
| codex: mansio-agent poll --format codex (SessionStart hook) | S0/S1 | 94.3/97.4/97.4 | 105.7/107.1/107.1 | 5 ms synthetic work -> explicit /v1/queue/ack after wake/enqueue; wake/enqueue is not processed | - | 11.25 / 44.516 | not per-adapter; transport answers in Reconnect table | adapter code exercised; no LLM turn |
| codex: mansio-agent codex-stop-hook -> codex queue (stub logs enqueue) | S1 | 95.7/96.4/96.4 | 97.3/98.6/98.6 | 5 ms synthetic work -> explicit /v1/queue/ack after wake/enqueue; wake/enqueue is not processed | 0.80/0.80/0.80 | 1.35 / 44.516 | not per-adapter; transport answers in Reconnect table | adapter code exercised; queue stub logs enqueue, not processed turn; audit: verified on interactive TUI only, codex exec S3 |
| opencode: opencode_wake.js on synthetic session.idle -> mansio-agent watch -> session.prompt stub | S0 (plugin idle event; audit: headless serve only, TUI unverified) | 122.2/123.7/123.7 | 109.0/115.0/115.0 | 5 ms synthetic work -> explicit /v1/queue/ack after wake/enqueue; wake/enqueue is not processed | 0.80/0.80/0.80 | 1.17 / 44.516 | not per-adapter; transport answers in Reconnect table | adapter plugin code exercised with synthetic host event; prompt stub logs call, no LLM turn; audit: opencode 1.19.0 V2 does not emit session.idle |

### Reconnect and lost-notification

| strategy / mechanism | trials | published | detected | lost | recovered by pull | lost after fallback | restart→detect p50/p95/p99 ms | warnings |
|---|---:|---:|---:|---:|---:|---:|---|---|
| fixed | 3 | 9 | 9 | 0 | 0 | 0 | 48.4/161.1/161.1 | - |
| adaptive | 3 | 9 | 9 | 0 | 0 | 0 | 54.7/73.1/73.1 | - |
| longpoll | 3 | 9 | 9 | 0 | 0 | 0 | 1.5/2.8/2.8 | - |
| sse / clean reconnect with Last-Event-ID | 3 | 9 | 9 | 0 | 0 | 0 | 0.8/1.1/1.1 | - |
| sse / reconnect without Last-Event-ID + pull fallback | 1 | 3 | 0 | 3 | 3 | 0 | - | - |
| sse / reconnect with >500 missed (replay truncation) | 1 | 505 | 500 | 5 | 505 | 0 | - | truncated |

### Key observations — fast (cached-auth, transport-isolated) profile

- **Idle load tracks the mechanism and exposes a ~660 empty-query/s server ceiling.** At 1 agent, empty polls/s are 4.80 (fixed, target 5), 1.20 (adaptive, target 1 steady state), 0.18 (long-poll, target 0.20 = 1/5 s), and 0 (SSE). At 100 agents the idle server request rate is ~475/s (fixed), ~111/s (adaptive), ~18/s (long-poll), 0 (SSE), with active-window server CPU 100% / 69% / 45% / 46% (fixed consumes one full pinned core before message work). At 1000 agents, fixed wants 5000/s and adaptive wants 1000/s; both saturate at ~660 empty queries/s, so measured idle empty polls/s/agent fall to 0.66 and 0.65. Long-poll stays at 182 req/s (0.18/s/agent) and SSE at 0.
- **Latency at 1 agent is mechanism-shaped, then dominated by safe points and server queueing.** Idle p50 `persist→detect`: fixed 116.6 ms (p95 169.5), adaptive 120.8 ms (p95 765.9, the 1 s backoff tail), long-poll 6.8 ms (wire notify 3.7), SSE 2.0 ms. During a 300 ms busy turn, SSE/long-poll detect within 2–7 ms mid-turn and wait ~290 ms at the safe point (`detect→safe point`), then hand off in 0.1–2.5 ms; fixed/adaptive often detect only after the turn, so their end-to-end `persist→delivery` is also ~300 ms. The runtime safe point, not the notification transport, bounds delivery.
- **At 100 agents, bursts queue behind the shared SQLite/thread-pool path even at 400 messages.** Fixed/adaptive idle `persist→detect` p50 rise to 322/446 ms; long-poll wire notify is 128 ms but cursor commit raises detect to 252 ms; SSE stays at 21 ms. `processed→ACK` p50 is 139 ms (fixed), 74 ms (adaptive), 131 ms (long-poll), 53 ms (SSE) because concurrent claim/ACK writes serialize on the backend's single SQLite connection.
- **At 1000 agents, fixed and adaptive collapse and even starve producers.** Fixed/adaptive observed p50 `persist→detect` = 2.55 s in idle rounds; `persist→processed` p50 = 4.0–4.6 s and `processed→ACK` p50 = 1.39–1.88 s. Publish phases hit the 30 s round budget: fixed persisted 975 of 2000 target messages (1025 publish timeouts) and adaptive persisted 1310 (690 failures); 902/902 and 1221/1221 observed samples were ACKed, while the remaining published messages were not completed inside the bounded observation window. Cursor advance alone took p50 1.36–1.85 s. Long-poll (2000/2000 ACKed) and SSE (2000/2000 ACKed) kept the server below the empty-query ceiling, though 1000 simultaneous message handoffs still queued: long-poll p50 notify 330 ms / detect 739 ms / processed→ACK 406 ms; SSE p50 detect 29.5 ms / processed→ACK 168 ms.
- **Memory stays modest.** Peak server RSS is 44.7–73.7 MiB across scenarios; peak client RSS is 27.2–68.1 MiB (1000 agents in one async client process).

### Key observations — real (production-auth) profile

- **At 1 agent, production auth is indistinguishable from the cached profile** (fixed p50 detect 98.5 vs 97.4 ms; long-poll 7.1 vs 7.0 ms; SSE 2.1 vs 2.0 ms).
- **At 100 agents, production auth roughly doubles detection and ACK time.** Fixed idle empty polls/s/agent drop from 4.72 to 2.89 and p50 `persist→detect` rises from 337 to 651 ms; adaptive from 449 to 857 ms; long-poll from 252 to 498 ms; SSE from 7.7 to 23.4 ms. `processed→ACK` p50 rises to 189–342 ms; server CPU is 133% (fixed), 109% (adaptive), 72–73% (long-poll/SSE).
- **At 1000 agents, the production token path makes the initial poll fail before any notification can be observed.** Fixed, adaptive, and long-poll recorded 0 samples/0 ACKed: 1000 concurrent initial requests exceeded the 15 s client timeout (1000 `HttpTimeoutError` loop errors), while the server still processed 2000 publishes at ~32/s (active-window CPU 86–90%). The lightweight poll loops exit on that error, so no polling results were produced; the auth microbenchmark below shows the underlying limit. SSE, whose 1000 streams were established and held, delivered and ACKed 810 of 836 persisted messages (1164 target publishes timed out in the 30 s round budget; 62 + 60 published messages missed the round window), with p50 detect 21.3 ms and `processed→ACK` p50 2219 ms, server CPU 155.5% (1.55 cores). This is an auth/queue scaling collapse, not evidence of message loss: unconfirmed queue messages remain persisted.
- **Auth microbenchmark (empty `GET /v1/query`, 100 concurrent, 300 requests, unpinned server):** at 1000 tokens production auth gives 49.3 rps and p50 1575 ms versus 817.2 rps and 110 ms for the cached fast path (server CPU 270% vs 94%); sequential throughput is 544 vs 592 rps and p50 1.61 vs 1.47 ms. At 100 tokens concurrent throughput is 433 vs 1326 rps. The culprit is the per-request token-store scan (`SELECT ... FROM tokens` plus constant-time comparison per row), `has_tokens` COUNT(*), and the per-request `UPDATE tokens SET last_used_at` commit.


## Interpretation

### What this means for P1 notification design

1. **Empty-poll load is the first scaling axis.** Fixed 200 ms polling is fine for one or a few agents (mean detect ~100 ms, no tail beyond 200 ms) but at 100 agents it already consumes about one server core in idle traffic and at 1000 agents it saturates a single Mansio SQLite process before messages are processed. Adaptive polling reduces idle traffic ~4–5x and is a reasonable self-tuning default, at the cost of up to the 1 s backoff cap in `persist→detect` (p95 766 ms at 1 agent; ~1.4–1.5 s under real auth at 100 agents).
2. **Bounded long-poll is the best polling-shaped compromise if the server supports it.** With a 5 s bound it cuts idle cycles to 0.2/s/agent, keeps `persist→detect` near wire latency at 1 agent (7 ms) and at 1000 agents keeps 2000/2000 messages ACKed while idle server load is ~182 req/s. The bound is a direct load knob: 2 s doubles idle cycles and in our first 1000-agent trial overloaded the prototype before readiness; 5 s did not. The prototype needs an async waiter map, disconnect cancellation, and a concurrent-waiter cap in core (see `LONGPOLL_API.md`).
3. **SSE-as-hint gives the lowest idle traffic and fastest wire detection, but is only safe with reconciliation.** Clean reconnect with `Last-Event-ID` lost 0/9 messages and replayed all missed events. Without `Last-Event-ID` the hint path lost all 3 outage messages; a pull/fetch fallback recovered 3/3. With 505 missed messages, replay returned 500 events plus a typed `truncated` warning and lost 5 at the hint layer; pull fallback recovered all 505. Therefore SSE must wake an agent that owns a durable cursor or queue claim; it must never be the sole delivery record. In our SSE arm the hint consumed via queue claim directly, so it bypassed the pull cursor commit; poll/long-poll `persist→detect` numbers include the cursor `advance` POST, which is a real ~3 ms cost at 1 agent and 0.36–1.85 s p50 under 1000-agent bursts.
4. **Separate processed from ACK, and enqueue from processed.** In our queue arms `processed→ACK` is the explicit `POST /v1/queue/ack` after 5 ms synthetic work: ~3 ms p50 at 1 agent (baseline `mansio-mailbox-exp` saw 13–17 ms with real Docker/Claude), rising to 0.07–1.9 s under 100-agent and 1000-agent write concurrency. In real runtime adapters, a watcher exit code 2, `codex queue`, or `session.prompt` is an enqueue/wake, not a processed ACK; the adapter table therefore reports the wake/latency separately and only an explicit later queue ACK as ACK. Per the runtime audit, all currently audited attached runtimes are S1/S0 turn-boundary (or S2 steer for hosted peers), so a notification that lands mid-turn waits for the runtime's safe point: the 300 ms busy-turn rows show `detect→safe point` ~290 ms for SSE/long-poll, while `safe point→delivery` is <3 ms for a persistent detector.
5. **Auth and the SQLite write path are first-order server costs today.** Production token validation is O(number of tokens) per request plus a write commit; at 1000 tokens and 100 concurrent requests the server falls to ~49 rps (vs ~817 rps cached) and consumes ~2.7 cores. Claims, ACKs, publishes, and cursor advances all share one SQLite connection, so even SSE (zero empty polls) sees `processed→ACK` p50 168 ms (fast) / 2219 ms (real) at 1000 agents. Practical follow-ups ranked by impact: index/hash token lookup and debounce/batch `last_used_at`; coalesce or move cursor `advance` (server-side subscription poll or batched commit); buffer/batch presence and ACK writes or shard the backend; bound long-poll waiters and cancel on disconnect.
6. **Safe-point model (shared with the runtime audit).** We use S0 idle, S1 turn boundary, S2 mid-turn steer, S3 never. Our synthetic delivery gate is S0/S1 only (300 ms busy turns), never S2/S3. The real adapter table records safe-point classes from the audit: Claude Code SessionStart poll (S0/S1), Claude Code Stop asyncRewake watcher (S1), Codex SessionStart poll (S0/S1), Codex Stop hook + `codex queue` (S1; audit: verified only on interactive TUI, `codex exec` is S3), OpenCode `session.idle` plugin (S0 for the event; audit: plugin verified only on headless `opencode serve`, TUI unverified, opencode 1.19.0 V2 does not emit `session.idle`).
7. **Adapter latency is dominated by process/startup and the default 1 s watcher interval.** Real `mansio-agent poll` hooks take ~106–124 ms from safe point (invocation) to rendered output, including Python startup, client connect and pull. The Stop-hook watchers (`claude-code watch`, `codex-stop-hook`, opencode plugin spawning `watch`) perform ~0.8 empty polls/s when armed (default interval 1.0 s), so a message arriving while armed has p50 `persist→detect` ~483–509 ms; when the message is already pending at the safe point, safe-point→wake/enqueue is ~97–115 ms. Fixing the default watcher interval to 200–500 ms or adding a long-poll/SSE-backed watcher would cut the armed-idle tail without extra polling load if the transport is per-agent long-lived.
8. **Baseline comparison.** `mansio-mailbox-exp` measured 0.203–0.249 s persist→detect with a 200 ms poller on Docker/Claude, and 13–17 ms processed→ACK (Claude turn dominated). Our fixed 200 ms arm at 1 agent gives p50 116.6 ms / p95 169.5 ms persist→detect (uniform 0–200 ms phase; no LLM) and 3.2 ms processed→ACK, consistent with the same transport cost; the difference in processed→ACK is the absent Docker/LLM path. Avoided model cost: $0 vs the baseline's $0.39 for its run.


## Coordination with runtime audit

The runtime audit peer session ('Agentabi runtime capability audit', tmux `mansio-runtime-audit`) was contacted before the harness was finalized and supplied:
- the safe-point vocabulary (`S0` idle, `S1` turn boundary, `S2` mid-turn steer, `S3` never) and the rule that an enqueue ACK is not processed ACK;
- runtime constraints from its branch `research/runtime-audit-20261218` (commit `ccf68c0`, summary `research/runtime_capability_audit_2026-12-18.md`): Claude Code TUI safe point S1 (Stop asyncRewake at S1/S0; watcher expiry can lose idle wake); Codex interactive TUI Stop hook + `codex queue` is S1 verified only on interactive TUI, `codex exec` is S3, app-server has S2 steer; opencode 1.19.0 V2 does not emit `session.idle` (plugin verified only on headless `opencode serve`, TUI unverified; peer steers at S2); agy S1 only; pi extension bridge verified live 2026-12-07; no audited agentabi adapter implements a true next-turn queue while busy;
- a preferred artifact format: one row per runtime/mechanism with columns runtime, mechanism, safe_point_class, persist→detect p50/p95/p99, safe_point→delivery p50/p95/p99, processed/ACK definition, empty polls/s, CPU/RSS, reconnect/lost-notification, status + evidence path.

The Runtime adapters table follows that row shape, including a per-mechanism server CPU / peak RSS column; full samples are in `results/adapters.json`. Adapter statuses mark exactly what was exercised: adapter code paths ran without LLM turns, with host enqueue/prompt/queue stubs and synthetic processing/ACK. Key results were sent back to the runtime audit peer with a pointer to this report and the exact JSON artifacts.

## Limitations and unverified

- **One host, one server process, loopback, SQLite backend only.** No NATS/Maildir/IRC, no multi-process or multi-host network delay, no pattern/namespace subscriptions in the benchmark. Absolute times are host-specific; relative ordering and scaling shape are the result. The 22-CPU host ran a desktop and other agent sessions (load ~1–2); server/client were pinned to disjoint 2-core sets and niced +5 to bound interference, but other pinned-core load can still shift absolute numbers.
- **Synthetic work is 5 ms, not an LLM turn.** This isolates transport/ACK from model time, but real agents spend seconds in a turn (baseline 6–18 s), which would make the safe-point wait dominate even more and changes the burst pattern of claims/ACKs. No expensive LLM calls were made.
- **`fast` auth is benchmark-only.** It caches token validation in memory without per-request writes; it is not product code and must not be used as an auth implementation. The `real` profile is the unmodified production path, and its 1000-agent poll scenarios hit the 15 s client timeout before any sample; poll loops exited on that timeout error, so sustained post-timeout retry behaviour is not measured. The `auth_microbench.py` numbers quantify the underlying ceiling.
- **Long-poll prototype is not a core implementation.** It subscribes/unsubscribes per request, does not cancel a waiter on client disconnect (bounded only by `wait_seconds`), and has no concurrent-waiter admission cap. At 1000 agents with a 2 s bound it saturated before readiness; the reported 1000-agent long-poll numbers use the 5 s bound. A production route needs the items in `LONGPOLL_API.md`.
- **SSE hint arm is not the same consumption contract as pull arms.** It consumes via queue claim and does not do a pull cursor `advance`; `persist→notify` (wire) is the comparable transport metric. The SSE slow-consumer `dropped` warning path (queue >256) was not exercised; only reconnect replay and `truncated` were. Reconnect tests used 3 trials for poll/adaptive/long-poll/clean-SSE and 1 trial each for the no-`Last-Event-ID` and >500 replay cases.
- **Runtime adapter tests stub the final runtime turn.** `codex queue` and opencode `client.session.prompt` are logged by stub executables/clients; Claude Code watchers exit 2 with wake text but no Claude turn is started. The tests exercise the real Mansio adapter CLI/plugin code, not the external CLIs themselves; statuses and evidence classes are aligned with the runtime audit. The opencode test injects a synthetic `session.idle` event, which the audit notes is not emitted on opencode 1.19.0 V2/TUI.
- **`processed→ACK` under concurrency is a shared-server write-queue measurement.** At 100/1000 agents, 5 ms synthetic work is small relative to the queued `claim` + `ack` HTTP/SQLite write path; the table reports `persist→processed` and `processed→ACK` separately so the write queue is visible rather than misattributed to processing.
- **No repeat variance run.** Each scenario ran once (single process, single host) with many samples inside it; p95/p99 include server queueing during the workload burst and are not confidence intervals. Re-running with `reproduce.sh` is the intended check for stability.

