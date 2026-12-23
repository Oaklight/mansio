# A7 negative results (coordinator)

## wlock v2 (`a001f9e5`, process-wide `threading.Lock` + flock with exponential backoff): fails X3 at N=128/256
Source: `ab-wlock` block `ab-wlock-n128-256` (lambda10, 3 seeds, main `e58a3b1b` vs wlock `a001f9e5`, interleaved, 2026-12-23
09:55-10:13Z). Medians over 3 seeds; all cells drained and verified, 0 wrong results, 0 dependency violations, 0 double acks.

| N | H/agent | peak-5s main -> wlock | claim-hit p99 ms main -> wlock (ratio) | ready-wait p95 ms | `BEGIN IMMEDIATE` total wait s |
|---|---|---|---|---|---|
| 128 | 0 | 66.0 -> 67.8 | 137.5 -> 213.4 (1.55x) | 1643 -> 1728 | 13.4 -> 19.2 |
| 128 | 20 | 67.4 -> 68.6 | 137.5 -> 247.0 (1.80x) | 1616 -> 2024 | 13.5 -> 89.2 |
| 256 | 0 | 131.0 -> 130.2 | 513.5 -> 566.1 (1.10x) | 1994 -> 2049 | 110.6 -> 102.1 |
| 256 | 20 | 130.0 -> 132.6 | 594.4 -> 566.1 (0.95x) | 2025 -> 2033 | 131.8 -> 104.9 |

X3 requires claim-hit p99 <= 1.10x main at N=128: **not met** (1.55x, 1.80x). Throughput is not regressed (0.98-1.03x).
Cause (single-cell evidence, N=128 H=20): wlock seeds 20261223/24 show a maximum `BEGIN IMMEDIATE` wait of 3.63 s / 4.05 s
(main: 0.15 s), total wait 89 s / 697 s (main 13.5 s), `done` p99 2.7 s / 3.8 s, and in seed 20261224 ready-wait p95 5.45 s
(sustain rule 4.0 s). This is write-admission starvation: a plain `threading.Lock` lets late arrivals barge ahead, and the
exponential cross-process backoff (0.2 -> 5 ms) makes the longest waiter the slowest to retry. Same failure class as the
write-lock starvation regression recorded in the Rosetta gateway_db README. v2 is not merged.
