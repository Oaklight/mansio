# Hot-path study — results and verdicts

Rules: `PREREGISTRATION.md` (frozen in `6dd1bfa`). Raw runs: `results/raw/*.json`
(checksums in `results/SHA256SUMS`); all tables: `results/SUMMARY.md`,
`results/summary.json` (`analyze.py`). Hosts: Buttercup, Monolith
(`taskset -c 0 nice -n 19`, 3 bench seeds, 5×2 RQ2 cells/host). Original tree =
`3bd4c64` src; optimized tree = PR head (`bc8d488` at run time, src unchanged
since). No model/network calls. Original RQ2 H1–H3 verdicts (#642/#644) are untouched.

## Verdicts (preregistered rules)

| Id | Buttercup | Monolith | Evidence |
| --- | --- | --- | --- |
| P1 correctness | supported | supported | every RQ2 and bench cell verified all tasks, 0 isolation/correctness violations; full suite + 15 new hot-path/fault tests pass (suite result recorded in PR) |
| P2 history independence | **supported** | **supported** | `mansio@opt` claim-hit p50 ratio H=50000/H=0: 1.03 / 0.48 (≤1.5). `mansio@orig`: 43.5 / 9.6. Orig p50 at H=50000: 373 ms (BC) vs opt 11 ms |
| P3 idle-poll lock contention | **supported** | **supported** | lock-retry sleeps at I=32: opt 4 / 0 vs orig 45,055 / 215,708. Throughput I32/I0: opt 1.00 / 0.87 (≥0.8; orig 0.74 / 0.85, so this clause barely discriminates on Monolith) |
| H3′ (Mansio better than `minimal_project_tuned`) | not met | not met | median paired deltas (opt − tuned): starvation gap +1.47 ms BC, +0.27 ms MO; wait p95 +1.82, +0.70; throughput −0.26, −0.76 tasks/s; CIs span 0 except CPU (+8.8 ms BC). Rule needs both hosts → **H3′ not supported** |
| P4 tradeoffs | reported | reported | below and in SUMMARY.md |

## What changed in measured behaviour

- Orig-code H3 re-replicated: `mansio@orig − minimal_project` CPU +105 ms (BC)
  / +41 ms (MO), throughput −4.3 / −2.8 tasks/s: same direction as #644.
- Optimization (`mansio@opt − mansio@orig`, RQ2): CPU −106 ms BC [−106, −97],
  −36 ms MO; throughput +3.8 BC [1.05, 9.17], +2.0 MO. Mansio CPU is now within
  ~5–9 ms of the tuned baselines; claim hit p50 ~0.13 ms above `minimal_project_tuned` (BC).
- Idle-poll claim (miss) p50: orig 0.9–333 ms (grows with history) → opt 0.03 ms.
- S2 on Buttercup at I=32: throughput opt 42 vs tuned baselines 55–58 tasks/s;
  untuned baselines 68–81. Opt CPU 2.3 s vs 1.5 s (tuned). Remaining per-claim
  cost is extra read round trips + Python. The read-only probe also *costs* the
  tuned baselines CPU on a saturated single core (they traded lock waits for reads).
- S3 (concurrency): throughput is flat from A=3 to 32 for every protocol
  (1 CPU, fsync-bound, 192 tiny tasks), so the preregistered knee statistic is
  noisy and **not informative**; values are in SUMMARY.md. Claim tail latency
  stays high at A=32 under write contention (Buttercup opt hit p99 1.2 s,
  Monolith 3.6 s); this change does not fix write-lock queueing on ack/claim.
  At H=5000 `mansio@orig` degrades to 10 tasks/s (BC, A=32) vs 46 for opt.
- Ready-backlog metrics: `idle_with_ready_fraction` ≈0.9+ in S2/S3 because
  agents far outnumber ready tasks (tiny single-project/chain workloads); in RQ2
  it is 0.07–0.12 with no clear protocol ordering. Treated as descriptive.

## Limits

One workload family, tiny tasks, 1 pinned CPU, local SQLite, 3 bench seeds,
5×2 RQ2 cells; RQ2 on tmpfs (matches #644), bench on btrfs. Results show the
history scan and idle write-lock cost are removed; they are **not** evidence of
general superiority over a competent minimal queue (H3′ not supported).
Scale-out beyond this is owned by `mansio-scale-eval`.
