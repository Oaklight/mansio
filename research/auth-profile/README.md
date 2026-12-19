# Auth path profiling (diagnostic only)

Base: benchmark commit `e475787` (new branch `research/auth-profile-20261218`). Nothing under `packages/` is modified. Temporary DBs only (Phase B on `~/.cache`, an NVMe filesystem, not tmpfs; Phase A on `/tmp`, which is tmpfs, so Phase A write cost is understated). No remote deployment. Python: `/data/pding/miniforge3/envs/mansio/bin/python`.

## Method
- **Phase A** (`profile_inproc.py`): in-process `TokenStore.validate_detailed` / `has_tokens`: cProfile, per-component timings, threaded contention (1/32/100 threads). Run first.
- **Phase B** (`matrix.py`, `auth_server.py`): real HTTP server (same `HttpAdapter`), authenticated `GET /v1/query`. Tokens 1/100/1000/5000 x concurrency 1/32/100 x 3 repeats, per ablation mode. Each cell has a fresh server on a copy of a seeded DB; server pinned to cores 20-21, client to 18-19. 60 requests (c=1) or 200 (c>=32) per cell; request timeout 15 s; cell wall cap 90 s.
- Every request is classified ok / http_error / timeout / other_error / incomplete. **Zero ok requests = FAILED (no percentiles). Any failure = PARTIAL.** Guard: abort if MemAvailable < 4 GiB or server RSS > 2 GiB (never triggered).
- Modes (class-level monkeypatch inside the research server process only): `real`; `no_write` (skip `last_used_at` UPDATE+commit); `indexed` (look up by `token_hash` index, still writes); `no_has_tokens`; `fast` (the benchmark's cache, all removed).

## Results
Phase B: 180 cells, 180 OK, 0 PARTIAL, 0 FAILED, 0 failed requests (`results/summary_phaseB.md`; raw `results/phaseB_*.json`). Phase A: `results/phaseA_profile.json`. Reruns: 5000 tokens / c=100 / `real` was rerun alone (`results/summary_rerun.md`: 12.1 rps vs 12.6) because an accidental overlapping launch touched the tail of the first run.

Median successful requests/s [min-max over 3 repeats], concurrency 32:

| tokens | real | no_write | no_has_tokens | indexed | fast |
|---:|---:|---:|---:|---:|---:|
| 1000 | 63.9 | 63.0 | 56.4 | 290.7 | 623.6 |
| 5000 | 12.8 | 14.1 | 14.0 | 291.8 | 478.4 |

## What the evidence shows
1. **The O(N) table scan is the dominant cost.** cProfile at 1000 tokens: `sqlite3 fetchall` is ~89% of `validate_detailed` time (0.141 of 0.158 s per 200 calls); the Python compare loop is ~4%; the `last_used_at` commit and `has_tokens` are negligible in-process. Removing the scan (`indexed`) lifts 5000 tokens / c=32 from 12.8 to 291.8 rps (~23x). Removing the write alone (`no_write`) or `has_tokens` alone changes nothing measurable.
2. **Once the scan is gone, the write path is the next cost, and it shows an intermittent stall.** `indexed` (write kept) vs `fast` (no write): 292 vs 478 rps at 5000/c32. In single-client (c=1) `indexed` cells the median request takes 3.6-6 ms, but many cells contain **one request of ~830 ms** (across all single-client cells in Phase B plus the repro, 13 of 70 contain a request slower than 500 ms, max 773-837 ms: `indexed` 10 of 22 cells, `no_has_tokens` 3, none for `real`, `no_write` or `fast`; 60 requests per cell), which alone drops the cell to ~50 rps. See "Reproducibility check" below. An earlier version of this README called ~56 rps "commit-bound"; that was wrong: the median request is fast and one stall dominates the cell. Cause of the stall is **unknown** (hypothesis: cold first write on a new thread-local connection or the WAL file of a freshly copied DB; not tested).
3. **Throughput collapses with concurrency, not just with N** (Phase A, in-process, `results/phaseA_1000_with_readonly.json`, a 1000-token-only rerun that added the read-only variant): at 1000 tokens, single-thread 1192 calls/s falls to 68 at 32 threads and 28 at 100, and a **read-only** variant falls the same way (546 -> 37 -> 27). So the collapse is not caused by SQLite writes. Mechanism (GIL contention while building 1000 `Row` objects per call) is a hypothesis; it was not isolated.
4. **Why the original `e475787` real/1000-agent run had 0 samples.** That run issued 1000 concurrent first requests against a path that serves ~65 rps at 1000 tokens, so draining them takes ~15 s, the client timeout, and `error_count` was 1000 `HttpTimeoutError`. That is an inference from these rates; this matrix tops out at concurrency 100 and does **not** reproduce 1000 concurrent requests. A zero-sample row there means FAILED, never "fast".
5. At 5000 tokens / c=100 the `real` p95 per repeat ranges 10.3-13.1 s over 6 runs (original 3 + rerun 3; medians 11.6 and 12.7 s) and the slowest single request was 13.3 s, against a 15 s timeout. No request timed out, but a larger burst would.

## Reproducibility check (indexed, 1000 tokens, c=1, 10 repeats)
Run alone (loadavg 0.06/0.15/0.26 before, no other benchmark process, per-cell loadavg in the JSON), client PID 655843, exit 0, `results/repro_indexed_1000_c1.json` (+ `.log`): 600/600 requests ok, 0 errors. Compared with the 3 original `indexed` 1000/c1 cells (57.6, 247.8, 57.1 rps):

| | rps per repeat | median rps |
|---|---|---:|
| original (3) | 57.6, 247.8, 57.1 | 57.6 |
| repro (10) | 140.4, 49.7, 52.1, 166.1, 164.6, 170.7, 145.8, 49.3, 52.8, 50.5 | 96.6 |

The throughput is **bimodal**: cells with the ~830 ms single-request stall run at ~50 rps (5 of 10: repeats 2, 3, 8, 9, 10), the others at 140-171 rps. Median per-request latency is 5.5-6.4 ms in all 10 repro cells; loadavg stayed 0.22-0.41, so host load does not explain the split. Conclusion: the ~50 vs ~150+ rps difference is the stall, not a steady-state rate; the repeat-to-repeat median (57.6 vs 96.6) is not reproducible because the stall hits about half the cells. The original `no_write` cells never show it; `fast` never shows it; one `no_has_tokens` cell (which keeps the write) does. Do not quote an `indexed` single-client rps as a stable number.

## Write-path stall investigation (instrumented)
Tooling: `sqlite_trace.py` (research-only: replaces `sqlite3.connect` inside the research server process and times every `execute`/`executemany`/`executescript`/`commit`/connect), `stall_probe.py` (fresh DB copy + fresh server per repeat, 150 sequential requests, per-request monotonic timestamps joined to the server trace), `pressure_run.sh`. Mode `indexed`, 1000 tokens, c=1, 10 repeats per condition, 150/150 requests ok in every non-pressure condition. Raw: `results/stall_*.json` (per-request ms, all connect/commit timings, WAL sizes, loadavg per repeat), `results/stall_*.log`, `results/pressure_runs.log`.

| condition (10 repeats) | first request >=100 ms | later requests >=100 ms (pressure rows: all requests, of 1500) | first request median / max (ms) | note |
|---|---:|---:|---|---|
| baseline | 4/10 | 0/1490 | 56 / 741 | commit of 268, 270, 650, 702 ms |
| baseline, run again later | 0/10 | 0/1490 | 47 / 60 | same config, no stall |
| `fsync` the DB copy before start | 0/10 | 0/1490 | 33 / 55 | |
| one write+commit in a separate connection first | 0/10 | 0/1490 | 37 / 58 | |
| DB on tmpfs | 0/10 | 0/1490 | 22 / 25 | |
| `real` mode baseline | 6/10 | 1/1490 | 147 / 746 | same pattern, smaller |
| background write pressure, no prep (2 runs) | 6/10, 2/10 | 217 and 188 of 1500 | 155 / 4945 and 75 / 15076 | one request hit the 15 s timeout (1499/1500 ok) |
| background write pressure, `fsync` prep (2 runs) | 4/10, 7/10 | 333 and 49 of 1500 | 89 / 3189 and 136 / 2627 | one 15 s timeout |

What the raw trace shows (evidence):
1. In every stalled baseline repeat (4 of 4 inspected), the stall is **one `commit` call**: 267.9, 269.6, 649.5, 702.2 ms. The preceding `UPDATE` execute, the connection creation (0.15-0.21 ms), `PRAGMA journal_mode=WAL` (1-2.5 ms) and the token SELECT are all fast. The other commits in the same run take 1-3 ms. So the delay is not connection setup and not a lock wait at the `UPDATE`.
2. The stall hits the **first request** (index 0) in all baseline stalls; after 20 requests the steady median is 8-9 ms and no later request is slow.
3. The stall duration is **not a constant**. The ~830 ms seen in the matrix runs is one observation; here 268-1002 ms occurred. Do not quote 830 ms as a property of the system.
4. It is **intermittent and time-dependent**: the same configuration gave 4/10 and later 0/10.
5. Under concurrent buffered writes on the same filesystem, slow commits appear **throughout** the run (not only the first request), up to a 15 s timeout, so commit latency here tracks write pressure on the filesystem.
6. `fsync`-ing the copied DB before the server starts did **not** remove stalls under pressure (4/10 and 7/10). The "freshly copied dirty pages" explanation is therefore not supported by the pressure runs. The no-pressure `fsync`, warm-write and tmpfs runs showed 0/10, but the matching baseline-repeat also showed 0/10, so those three runs do not discriminate.

Inference (not proven): the stall is filesystem commit/fsync latency (the DB lives on btrfs with zstd compression, a copy-on-write filesystem; other sessions on this host also write to it), most visible on the first WAL commit because that one creates the `-wal` file. Not tested: the first-commit-creates-WAL explanation specifically, the btrfs mount options, SQLite `synchronous` level (default FULL in this process, unchanged), and a non-btrfs NVMe filesystem.

Other limits: host load was not controlled (loadavg 1.4-4.2 in no-pressure runs and 4-9 in pressure runs; other agent sessions were running); the pressure runs are a deliberate stress (a looping 768 MiB buffered `dd` into `~/.cache`, removed afterwards), not a model of production I/O. No product code was changed. A product-level conclusion (for example whether `last_used_at` should be written on every request) is out of scope here.

## Limits (not verified)
One host, loopback, SQLite, one process; 3 repeats per cell, only median and range reported (not confidence intervals); the single token used is the middle row (the scan breaks at a match, so worst case is somewhat worse); `fast`/`no_write`/`indexed`/`no_has_tokens` are research patches, not product code and not security-reviewed; Phase A ran on tmpfs; no change to the auth path was made or proposed for merge. Whether `validate_detailed` should use the index is a separate product decision.

## Reproduce
```bash
PY=/data/pding/miniforge3/envs/mansio/bin/python
$PY research/auth-profile/profile_inproc.py
$PY research/auth-profile/matrix.py --modes real --out research/auth-profile/results/phaseB_real.json
$PY research/auth-profile/matrix.py --modes no_write,indexed,no_has_tokens,fast --out research/auth-profile/results/phaseB_ablation.json
$PY research/auth-profile/summarize.py research/auth-profile/results/phaseB_real.json research/auth-profile/results/phaseB_ablation.json
```
Run one matrix at a time: concurrent runs share cores and corrupt the numbers.
