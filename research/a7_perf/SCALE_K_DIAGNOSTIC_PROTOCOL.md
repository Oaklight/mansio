# A7 scale K diagnostic: N=4096 shard count (frozen before data, 2026-12-25)

## Context and frozen base

A5 (`SCALE_A5_PROTOCOL.md` / `SCALE_A5_RESULTS.md`) already ran gate ON, K=8, N=4096, H=0, poll=0.16 s, cap=400 s, seed 20270130. It was not clean: 48,164/49,152 verified, 298 dead, 690 never claimed, CPU saturation, and claim-hit p99 above the 8 s lease. A5 N=1024 and N=2048 were clean. That failed cell and its seed are not rerun or retuned. Its deleted event archive cannot answer the old dependency question retroactively.

This diagnostic tests the untested shard-count lever. Base is exactly `b8c18bde551d84186f1b69e6cf08028db9bd40de`. `origin/main` advanced to `4bed0dd4e2b5eee015d2c89a8634037906cd507d` during setup with SnugPy D1 evidence only; the approved plan says to retain the pinned base or stop and re-freeze, not silently rebase. Production `src/` and `research/v1_scale/` must be byte-identical to the base. New launcher, tests, and this protocol are the only diagnostic additions. The measured diagnostic HEAD is recorded in `TREE_HEAD` and the run provenance before the first cell.

No model calls, DeepSeek, paid fallback, or development-host formal runs. lambda10 only, through the existing `slot.sh`, cores 0-11, nice 10, one A7 job at a time. Recheck active jobs, slot state, seed/path freshness, memory, fds, threads, disk, and other-team occupancy immediately before launch. Do not touch `/var/tmp/pding/mansio-v1-scale`, `/tmp/pding-gwbench*`, or other teams' artifacts. The slot script alone accesses its existing gateway disk lock.

## Frozen cells

One fresh common seed, **20270140**, shared by all arms. Exactly three cells in fixed order **K=2, K=4, K=1**:

| fixed order | system | N | H/agent | arrival | K | gate | poll_s | cap_s | lease_ms | work/window/jobs | fault |
|---:|---|---:|---:|---|---:|---|---:|---:|---:|---|---|
| 1 | mansio | 4096 | 0 | uniform | 2 | ON | 0.16 | 400 | 8000 | defaults (2 s / 20 s / 3) | none |
| 2 | mansio | 4096 | 0 | uniform | 4 | ON | 0.16 | 400 | 8000 | defaults | none |
| 3 | mansio | 4096 | 0 | uniform | 1 | ON | 0.16 | 400 | 8000 | defaults | none |

Gate ON means `MANSIO_V1_LOCAL_WRITE_ADMISSION=1`. Each cell has 49,152 tasks. Maximum three cells. No resume, skip, repeat, extra seed, extra arm, or retuning after seeing data. A5 K=8/seed 20270130 is context only, not a matched arm.

K changes cross-process SQLite contention **and** threads/process, GIL domains, connections, agent-to-shard mapping, and the scope of the process-wide FIFO gate. The producer remains a separate writer. Therefore this is a dose-response diagnostic, not clean isolation or proof that cross-process contention is the sole cause.

## Execution and retained evidence

`research/a7_perf/scale_k_diag.py` calls `require_lambda10()`, checks gate/core/nice/fd context, verifies the exact archived tree against a trusted base archive, refuses existing/symlinked roots, and redirects `runner.WORKROOT` to a fresh run-specific directory under `/var/tmp/pding/a7/runs/`. Each cell runs in an owned subprocess/session with a bounded timeout. The normal runner and shard path are retained; only the producer child gets a research wrapper that records attempted/successful enqueue IDs so a cap/early stop does not erase producer evidence. `run_cell(cell, keep=True)` retains the DB/WAL/SHM, configs, logs, outputs, durable claims, and `events.json.gz`.

After each cell, all children must have exited. The analyzer uses SQLite online backup from a read-only source after quiescence; original evidence is not opened for recovery or checkpointing. It verifies event compressed-byte SHA-256, decompresses events, reconciles durable claims and producer evidence, recomputes correctness counters from final rows/events, and checks tree hashes again. Remote hashes are appended after each cell and finalized only after cleanup. Any missing/torn/inconsistent artifact is an evidence failure, not a performance result.

For unresolved work, final DB rows and durable claims are reconciled with the deterministic DAG. The report partitions all non-ACKed tasks into `not_enqueued`, `dead_descendant`, `claimed_unresolved`, `ready_unexplained`, and `blocked_unresolved`, with direct blockers and dead roots. The existing `counts.never_claimed` is not authoritative because in-flight claims can be omitted from memory. A claimed task at the cap is not called never-claimed or corrupt merely because its ACK did not finish.

## Metrics and decision rules (fixed now)

Clean/sustained retains A5's meaning: drained before cap, 49,152/49,152 verified, ready-wait p95 <=4 s, and zero wrong results/missing rows/dependency violations/double-accepted ACKs/errors. Dead tasks, reclaims, stale-ACK rejections, multi-claims, claim-hit p99, lock wait, polls, throughput, CPU/task, absolute shard CPU, load, PSI, RSS, and producer lag are reported separately. `host_cpu_limited` is not compared across K because the harness computes its cap as `min(K, allowed_cores)`.

Stop immediately for wrong/missing/dependency/double-ACK correctness failures, malformed or inconsistent evidence, harness exceptions/status/forced kills, abnormal child cleanup, provenance mismatch, memory abort/OOM, fd/thread exhaustion, or slot/cell timeout. **Ordinary non-clean performance outcomes do not truncate the remaining frozen K cells**; this is the approved diagnostic design and differs intentionally from A5 escalation. No further cell is added after the three.

Declare a descriptive **K association** only if all three valid cells exist, K=1 is clean/sustained, K=4 is not, and verified fraction is non-increasing as K rises 1 -> 2 -> 4 (ties allowed). Otherwise report no association/incomplete. One common seed and the confounds above prohibit causal, sole-cause, or general-superiority claims. Latency percentiles over claimed tasks are biased in incomplete cells and are secondary to verified fraction and the dependency partition.

## Follow-up gates

This diagnostic can motivate a hypothesis; it does not approve a production candidate. Any candidate needs a separate preregistration, smallest scoped implementation, matched interleaved A/B on lambda10 with fresh seeds, crash/pause fault coverage, FULL/WAL/fence/lease/ACK/revision preservation, compatibility and rollback notes, independent exact-head review PASS, final-head evidence, and green CI. Negative or inconclusive results are committed with raw hashes and slot lines. No merge if a gate fails.
