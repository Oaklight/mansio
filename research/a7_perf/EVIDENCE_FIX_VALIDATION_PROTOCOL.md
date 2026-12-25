# Evidence-fix validation (E0) — frozen before data, 2026-12-25

## Purpose and boundaries

Validate only the follow-up research-harness evidence fix after the frozen K campaign stopped on malformed K=4 output. This is a correctness/fault-recovery and artifact-integrity pilot, **not** a scale result, K rerun, or causal performance comparison. Original A4/A5/K protocols and failed verdicts remain unchanged. No model calls, paid routes, or production `src/` changes are involved.

Formal execution is lambda10 only through `slot.sh`, cores 0-11, nice 10, gate `MANSIO_V1_LOCAL_WRITE_ADMISSION=1`, with a fresh exact-head `git archive` and fresh run root. The exact head and tree/source hashes are recorded before the first cell. Full and heavy tests run remotely. Other runtime candidates remain held until a separate explicit window.

## Frozen cells

Fixed order; maximum three; fresh seeds never used by A4/A5/K:

| order | N | seed | K | H | fault | poll_s | cap_s | lease_ms |
|---:|---:|---:|---:|---:|---|---:|---:|---:|
| 1 | 64 | 20270141 | 2 | 0 | none | 0.02 | 120 | 8000 |
| 2 | 64 | 20270142 | 2 | 0 | crash | 0.02 | 120 | 8000 |
| 3 | 64 | 20270143 | 2 | 0 | pause | 0.02 | 120 | 8000 |

All use the `mansio` system, uniform arrival, and default work/window/max-attempt settings (2 s / 20 s / 3). Each cell has 768 tasks. `validate_evidence_fix.py` uses `runner.run_cell(..., keep=True)` and retains DB/WAL/SHM, configs, logs, claims, outputs, and events.

## Pass and stop rules

Every cell must have `status=ok`, `end_reason=drained`, 768/768 verified, zero wrong results, missing rows, dependency violations, and double-accepted ACKs, no abort or forced cleanup kill, valid expected output/event artifacts with matching event SHA-256, and no leftover temporary output. The normal cell must also have zero errors. Crash must record SIGKILL and respawn; pause must record SIGSTOP and SIGCONT. Fault-cell errors and stale-ACK rejections are disclosed, not hidden.

X4 is limited to the unchanged production source hash and the retained FULL/WAL/fence/lease/ACK test suite; power-loss and other filesystems are not claimed. X3 cost is measured/disclosed and is not a veto. Any failure stops subsequent cells. No retuning, repeat, replacement seed, or additional cell is allowed under E0. A later resource-aware 2048/4096 experiment requires a separate prospective protocol and exact candidate head.
