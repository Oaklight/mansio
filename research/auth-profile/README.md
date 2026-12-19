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
2. **Once the scan is gone, the per-request write becomes the next floor.** `indexed` (write kept) vs `fast` (no write): 292 vs 478 rps at 5000/c32, and single-client `indexed` is ~56 rps with 17% server CPU (commit-bound) vs ~430 for `fast`. `indexed` also has high run-to-run spread (min 89.6, max 269.6 at 5000/c100; 57-248 at 1000/c1). This is an inference from the ablation, not a separate fsync measurement.
3. **Throughput collapses with concurrency, not just with N** (Phase A, in-process, `results/phaseA_1000_with_readonly.json`, a 1000-token-only rerun that added the read-only variant): at 1000 tokens, single-thread 1192 calls/s falls to 68 at 32 threads and 28 at 100, and a **read-only** variant falls the same way (546 -> 37 -> 27). So the collapse is not caused by SQLite writes. Mechanism (GIL contention while building 1000 `Row` objects per call) is a hypothesis; it was not isolated.
4. **Why the original `e475787` real/1000-agent run had 0 samples.** That run issued 1000 concurrent first requests against a path that serves ~65 rps at 1000 tokens, so draining them takes ~15 s, the client timeout, and `error_count` was 1000 `HttpTimeoutError`. That is an inference from these rates; this matrix tops out at concurrency 100 and does **not** reproduce 1000 concurrent requests. A zero-sample row there means FAILED, never "fast".
5. At 5000 tokens / c=100 the `real` p95 per repeat ranges 10.3-13.1 s over 6 runs (original 3 + rerun 3; medians 11.6 and 12.7 s) and the slowest single request was 13.3 s, against a 15 s timeout. No request timed out, but a larger burst would.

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
