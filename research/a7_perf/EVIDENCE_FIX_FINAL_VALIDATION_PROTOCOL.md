# Final-head evidence-fix validation (E0b) — frozen before final-head data, 2026-12-25

## Reason for a new protocol

E0 (`EVIDENCE_FIX_VALIDATION_PROTOCOL.md`) is preserved unchanged. Its candidate `2d0a9fd741e44dc090388cb2ffe6faddb89ec7f2` was archived against main `ea05f74788c97d7adf870f2a8294a33152bfb7b4`, but main advanced to `7055e69ddc695830404252261aa486ea0ce45004` through #687 at `2026-12-25T10:44:48Z`, before E0 launched at `10:45:07Z`. #687 changes the executed production scheduler path. E0 was therefore stopped at `10:45:57Z rc=143`: its normal seed-20270141 cell passed, crash seed 20270142 was interrupted, and pause seed 20270143 did not start. Lambda10 `/var/tmp/pding/a7/runs/e0-2d0a9fd7-n64-s20270141-43/ABORTED_STALE_HEAD.json` records the abort; existing artifacts are unchanged. E0 is partial stale-head evidence, not a passed campaign or final-head evidence.

E0b is a new prospective protocol, not a retroactive amendment or a rerun of those seeds/cells. It integrates current main `7055e69ddc695830404252261aa486ea0ce45004` before freezing the candidate. The exact candidate head and tree/source hashes are recorded in a fresh `git archive` before launch. If `origin/main` advances again before launch, the coordinator must stop and re-freeze; no silent rebase is allowed. Once launched, the run speaks only for its pinned exact head; any later main advance is disclosed and final integration requires green final-head CI rather than an unsupported PASS claim.

## Prelaunch re-freeze 2 (no formal cell data)

Candidate `c23cdf5ae69c9687e10a1ac8ca295fe174823401` passed its exact-archive suite (276 passed, 1 skipped) against main `7055e69ddc695830404252261aa486ea0ce45004`, but main advanced to `e8d5a5eb630f2d5bec5af9e4e760f6be57b3d33f` through #688 at `2026-12-25T10:46:15Z` before any E0b cell launched. That candidate and archive are preserved but abandoned for formal E0b execution. #688 adds the fail-closed sequential lane probe, its tests, and CI workflow changes. The candidate now integrates `e8d5a5eb630f2d5bec5af9e4e760f6be57b3d33f`; this addendum is committed before formal data. Seeds 20270144-46 remain unused, so this is a documented prelaunch re-freeze, not a rerun or retroactive results amendment. All open PR merges are held until actual launch to avoid another integration race.

## Scope and execution

Validate only the research-harness dump-race and malformed-output fixes. This is correctness/fault-recovery and artifact-integrity validation, not a scale result, K association, or causal performance comparison. Original A4/A5/K protocols and failed verdicts remain unchanged. No model calls, paid routes, or intentional production `src/` edits are part of this follow-up; integrated main source is compared byte-for-byte with the archived main reference.

Lambda10 only through `slot.sh`, cores 0-11, nice 10, gate `MANSIO_V1_LOCAL_WRITE_ADMISSION=1`, fresh run root, outer bound 900 s. Full/heavy tests run remotely on the exact archived candidate. All other runtime candidates remain held until a separate explicit window.

## Frozen cells

Fixed order; maximum three; fresh seeds not used by A4/A5/K/E0:

| order | N | seed | K | H | fault | poll_s | cap_s | lease_ms |
|---:|---:|---:|---:|---:|---|---:|---:|---:|
| 1 | 64 | 20270144 | 2 | 0 | none | 0.02 | 120 | 8000 |
| 2 | 64 | 20270145 | 2 | 0 | crash | 0.02 | 120 | 8000 |
| 3 | 64 | 20270146 | 2 | 0 | pause | 0.02 | 120 | 8000 |

All use `mansio`, uniform arrival, and default work/window/max-attempt settings (2 s / 20 s / 3), totaling 768 tasks per cell. `validate_evidence_fix.py` retains DB/WAL/SHM, configs, logs, claims, outputs, and events through `runner.run_cell(..., keep=True)`.

## Pass and stop rules

Every cell must have `status=ok`, `end_reason=drained`, 768/768 verified, zero wrong results, missing rows, dependency violations, and double-accepted ACKs, no abort or forced cleanup kill, valid expected output/event artifacts with matching event SHA-256, and no leftover temporary output. The normal cell must also have zero errors. Crash must record SIGKILL and respawn; pause must record SIGSTOP and SIGCONT. Fault-cell errors and stale-ACK rejections are disclosed.

X4 is limited to byte-identical integrated production source versus the archived main reference and the retained FULL/WAL/fence/lease/ACK tests; power-loss and other filesystems are not claimed. X3 cost is measured/disclosed, not a veto. Any failure stops subsequent cells. No retuning, repeat, replacement seed, or additional cell is allowed under E0b. Resource-aware 2048/4096 and intra-/inter-project/mixed scaling require separate prospective protocols and exact candidate heads.
