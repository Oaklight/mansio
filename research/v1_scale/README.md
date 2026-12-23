# Mansio v1 scale characterization (Stage A + Stage B)

Status: Stage A `已完成` (144/144 cells, lambda10). Stage B `已完成` at capacity A=8; 32/128/1024 `阻塞`.
Frozen design: `PREREGISTRATION.md` (Stage A, amendments A1-A5), `STAGE_B_PROBE_PREREGISTRATION.md`,
`STAGE_B_PREREGISTRATION.md`. Verdict rules were applied as written; no definition was changed after seeing data.
Prior-work setups used for comparison: `docs/research/SCALE_PRIOR_WORK_SETUPS.md`. Scope guard: `docs/research/AUTHOR_MOTIVATION_SCALE_ADDENDUM.md`.

## Execution host rule
Formal runs execute only on lambda10 (see `docs/research/EXECUTION_HOST_POLICY.md`); entry points refuse to run elsewhere (`hostguard.py`).

## Provenance
- Host for all evidence: `lambda10` (12 allowed cores, `taskset -c 0-11 nice -n 10`, node-local ext4 `/var/tmp`, Python 3.12.16, SQLite 3.54.1, kernel 5.15).
- Stage A code: git `c28e04f`, clean tree, production `src/mansio_v1` unmodified.
- Raw cells: 144 JSON (main 60, poll250 36, shape 24, validation 12, faults 12), archive `raw-l10.tar.gz`
  sha256 `5bfc154326b5800308460a4e0a017c192dadcec9358554cb289724d7ae24d06a` (untracked; lives on lambda10 and the coordinating host under `/var/tmp/pding/mansio-v1-scale/`). Per-cell sha256 is in `results/summary.json:raw_sha256`.
- Committed: `results/summary.{json,md}` (analyzer), `results/verdicts.json` (`verdicts.py`), `results/stage_b/*`.
- Five early cells run on the coordinating laptop are **LOCAL partial, not evidence**, never aggregated here.
- Reproduce: `python -m research.v1_scale.runner matrix --block <b>` on lambda10, then `analyze.py` and `verdicts.py --raw <dirs>`.

## Stage A: what was run
No-LLM workload; logical agent = one thread with its own SQLite connection; 8 shard OS processes (K=8) plus 1 producer.
Tasks: 3 four-stage jobs per agent, 30% preloaded, rest arriving over 20 s, work lognormal mean 2 s (cap 6 s), lease 8 s,
cross-project dependency at stage 3, sha256 oracle. N in {8,32,128,256,1024}; history H in {0,20N} acked rows; 3 seeds
(poll250 block: 2 seeds). Systems: `mansio` (production `MailboxQueue`), `indexed` (matched baseline: counters, partial indexes, read-only readiness peek), `indexed_pl` (adds a per-process write mutex; poll250 block only).
"Sustains" = drains before cap, 100% verified, ready-wait p95 <= 4.0 s, in all seeds.

## Stage A results (medians over seeds; full table `results/summary.md`)
| N | H | system | verified/total | peak-5s tasks/s | claim-hit p99 ms | ready-wait p95 ms | CPU ms/task | sustains |
|---|---|---|---|---|---|---|---|---|
| 32 | 0 | mansio | 384/384 | 17.4 | 41 | 1718 | 207 | yes |
| 32 | 0 | indexed | 384/384 | 17.8 | 25 | 1734 | 9.9 | yes |
| 128 | 0 | mansio | 1536/1536 | 67.8 | 688 | 1811 | 116 | yes |
| 128 | 0 | indexed | 1536/1536 | 68.2 | 69 | 1639 | 7.2 | yes |
| 256 | 0 | mansio | 3072/3072 | 124.2 | 5341 | 5956 | 174 | no |
| 256 | 0 | indexed | 3072/3072 | 131.4 | 176 | 1965 | 6.5 | yes |
| 128 | 20N | mansio | 1536/1536 | 59.0 | 2697 | 4818 | 223 | no (host-CPU-limited flag, 3/3) |
| 128 | 20N | indexed | 1536/1536 | 67.0 | 66 | 1710 | 7.3 | yes |
| 1024 | 0 | mansio | 0/12288 | 0 | 12241 | 50430 | n/a | no (stopped `infeasible_early`) |
| 1024 | 0 | indexed | 149/12288 | 4.6 | 10071 | 51997 | 4476 | no (stopped `infeasible_early`/cap) |
| 1024 | 0 | indexed_pl, poll 250 ms | 12288/12288 | 513.5 | 526 | 1897 | 2.7 | yes (2 seeds) |

Peak rates of `indexed` and `indexed_pl` at N=256/1024 are about N / mean-work (128 and 512 tasks/s), so those cells are worker-bound: the scheduler did not reach its own ceiling there. Their ceilings are therefore lower bounds.

### Verdicts against the preregistered rules (`results/verdicts.json`)
- **S1 correctness: 已验证 (not falsified).** 115 cells reached drain: 0 wrong results, 0 dependency violations, 0 double-accepted acks, 0 missing rows, all verified. The 29 non-drained cells (end reasons `infeasible_early`, `cap`) also show 0 wrong results/violations. `indexed` ended 969 tasks in `dead` state in the ten N=1024 cells of both poll settings (max_attempts exhausted while host CPU was saturated); `mansio` had 0 dead.
- **S2 sustained ceiling (largest N with all seeds sustaining):** mansio H=0: 128 (poll 20 ms and 250 ms); mansio H=20N: 32 at 20 ms, none of {128,256,1024} at 250 ms; indexed: 256 at both H and both polls; indexed_pl (poll 250 ms): 1024 at both H. The prediction (mansio ceiling at 20N <= at 0) was not falsified (32 <= 128).
- **S3 matched baseline: headline "not competitive" is NOT claimed by the rule.** Mansio is worse on 4/4 metrics at N=128 and N=256, 2/4 at N=32, 1/4 at N=8 and N=1024; the rule needs >=3 of 4 metrics at >=3 of 5 N values, met at 2. Descriptively, at N>=128 mansio is worse in every seed on all four metrics, CPU per task is 7-27x higher at all N <= 256, and claim-hit p99 is 10x (N=128) and 30x (N=256) higher. NaN comparisons at N=1024 (mansio verified 0 tasks) count as no difference.
- **S4 fault recovery: 部分完成.** All 12 fault cells ended with all tasks verified (1536/1536), none dead, no double ack, with 15-16 in-flight claims at fault time. Pause: stale acks rejected (15-16 per cell), zero accepted. Recovery delay p95 after lease expiry per seed: mansio 1.3/4.1/2.1 s; indexed 1.9/5.1/2.5 s, so one `indexed` seed exceeds the 5 s bound by 0.06 s under the strict per-seed reading. Crash cells: reclaim latency `未确认`; the recorded reclaim count is 0 (the killed shard's claim events are not recovered by the harness, inference), so only the outcome criterion is checked there.
- **S5 sharding validity: 已验证 at N=32 and 128.** One-process-per-agent vs K=8: throughput ratio 0.98-1.02, ready-wait ratio 0.96-1.05 (limit +-25%). K=8 at N>=256 is not cross-checked by the one-process form.

### Real-agent extrapolation (extrapolation, not measured)
If each real task occupies an agent for d seconds and claim cost is unchanged, the sustained-rate measurements imply about R*d concurrent agents. Using the measured sustained rate (mansio, H=0, N=128: 67.8 tasks/s) this gives about 680 / 2,000 / 4,000 agents for d = 10 / 30 / 60 s; at H=20N (N=32: 17.4 tasks/s) about 170 / 520 / 1,040. Real agents poll less often than 20 ms and call LLMs outside the queue, so treat these as arrival-rate bounds only.

## Stage B (real models, lambda10, free Rosetta models only)
Capacity gate (lambda10 probe, 179 calls, no 429/5xx): verified concurrency inkling-2-small 4, nemochonk-nano >=12 (call-capped), nemochonk-flash 4, ergo 8, muse-spark-open 1. Sum 29 < 32, so by the frozen rule capacity A=8; the 32 and 128 steps are **阻塞**; 1024 was not attempted. Reason: shared-service latency inflation above those concurrencies, not throttling.

| arm | repeats | wall s | verified | model calls | max in-flight | tokens |
|---|---|---|---|---|---|---|
| serial_nano | 1 | 65 | 48/48 | 48 | 1 | 22,423 |
| par8_nano | 2 | 10 / 11 | 48/48 each | 48 / 48 | 8 | 22,570 / 22,451 |
| par8_mixed | 2 | 12 / 11 | 48/48 each | 50 / 49 | 8 | 27,128 / 25,697 |
| crash8_mixed | 1 | 97 | 48/48 | 49 | 8 | 27,097 |

Observed wall-clock reduction 5.5-6.5x for 8 agents vs 1 (time-weighted mean in-flight 6.4-7.1). In the crash arm one nano and one flash agent were killed at t=4 s; both orphaned tasks were re-claimed after the 90 s lease, one by an agent running a different model (`inkling-2-small`), and finished verified without a duplicate ack. Cost is a token count only; no price is exposed.

## Limitations
- Single host, single run window; lambda10 load average before cells had median 14 on 12 allowed cores (includes this campaign's own prior cell; other tenants `未确认`). Absolute numbers are host-specific; ratios between systems are more portable.
- Thread-per-agent harness with 20 ms (and 250 ms) polling; K=8 shards. Does not model real agents' think time.
- N=1024 mansio and indexed cells are capped by host CPU (`host_cpu_limited` set), so they show where this harness plus host stop, not a pure scheduler limit.
- Workload shape: `skewed` arrival ended at ready-wait p95 22-53 s for both systems at N=128/256; cause `未确认`.
- Stage B: 48 easy tasks, small free models, <=8 agents, one crash fault, shared-service capacity measured at one point in time. No claim about 32/128/1024 real agents, cost, or cross-provider behaviour.
- `stage_b/agent.py` carries one unused variable (ruff F841) in the committed state that ran; left unchanged to keep the run provenance.

## Known harness issues found in review of PR #647 (disclosed; fixes go in the follow-up PR)
- **Crash reclaim (affects S4 crash cells):** a claim was logged only after the work sleep, so a SIGKILLed shard's in-flight claims are absent. Besides `reclaims=0`, ready-wait for those ~15-16 tasks per crash cell is measured from the reclaim claim, not the first one (slightly understated). Amendment A6 adds a durable claim log.
- **Events archive collision (evidence archival, not metrics):** `Cell.id` omits the poll interval, so `poll250` cells share the id of `main` cells with the same system/N/H/seed. Their per-cell raw JSON (committed summary inputs, hashed in `summary.json`) is unaffected because metrics were computed at run time, but the untracked `events.json.gz` of the earlier run was replaced by the later one, so `events_sha256` of those `main` cells no longer matches a stored file. Raw-JSON archive hash above is unaffected. (Inferred from code and from duplicate cell ids; not re-checked on lambda10.)
- **Stage B agent:** it acks an empty result if the model call fails (no code block, 429, timeout). This did not occur in the reported runs (0 non-200 responses, 48/48 artifacts re-verified by the oracle at the end), so the Stage B results stand; the agent must not be reused for paid runs unchanged.
- **Stage B arm runner:** no `try/finally` around child processes; the call/token caps are enforced by its polling loop only. No cap was reached in the reported runs.
- Minor: SIGTERM dump is not lock-protected; `done` retry policy differs by exception type; `harness_error` cells would be skipped on re-run (0 occurred: 144 ok, 0 failed); the end-to-end test writes under a fixed `/var/tmp/pding` path; probe and pipeline read the two key env vars in opposite precedence (only one was set in the runs); a missing `unshare` would be reported as model failure (it worked on lambda10: all oracle checks ran).

## Comparability to prior work
Agensh (1024 agents, 16 nodes, staggered start), ScaleMAS (1-8 real agents, simulated faults) and DeLM (n=2,4) are not reproduced; our Stage A is a scheduler-only logical-agent test at 8-1024 and Stage B is a real-model test at 8. Detail: `docs/research/SCALE_PRIOR_WORK_SETUPS.md`.

## Not done
Post-optimization comparison against the performance branch: `未开始`; needs an agreed SHA from the performance agent. Rows will be added beside, never replacing, the frozen-baseline rows.
