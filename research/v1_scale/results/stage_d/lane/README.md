# Free lane throughput probe (lambda10, 2026-12-23 15:14-15:16 UTC)

Method: `research/v1_scale/lane_probe.py` at `84966c2`, run once per batch on lambda10 (cores 36-47, nice 19), key in process env only, exact route ids, no fallback, per-model concurrency 2, models probed one after another, zero-rate ledger, `max_tokens` 256, tiny prompt, no content recorded. Calls: 18 (flash + ergo batch, halted) and 15 (nano batch). Status `已验证` for what the files show; scope: one snapshot per model, not capacity evidence.

| route | calls | clean | median / max latency | c=1 | c=2 | note |
|---|---|---|---|---|---|---|
| `mansio/nemochonk-flash` | 15 | 15 | 1.02 s / 1.23 s | 7/7 | 8/8 | clean lane |
| `mansio/ergo` | 3 | 0 | none | 0/3 | not run | HTTP 503 on all 3 calls (0.5-0.6 s); the 3-error burst rule halted the batch |
| `mansio/nemochonk-nano` | 15 | 15 | 1.00 s / 1.13 s | 7/7 | 8/8 | clean lane; probed in a separate batch after the halt |
Consequences: flash is usable as the homogeneous baseline model, nano as an auxiliary control, `mansio/ergo` is not usable at this moment and is not replaced by another route. It may be re-probed later with a small call count (not repeatedly). `inkling-2-small` and `muse-spark-open` were not probed (excluded by the owner). Load average at probe start was 58 (shared host).
Files: `lane-flash-ergo.json`, `lane-nano.json`, ledgers, logs, `SHA256SUMS`. The JSON files match the sha256 of the copies on lambda10.
