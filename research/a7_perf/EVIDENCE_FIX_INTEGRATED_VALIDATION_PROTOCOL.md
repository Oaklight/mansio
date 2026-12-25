# Integrated-head evidence validation (E0c) — frozen before data, 2026-12-25

## Prior evidence and reason for fresh cells

E0 was aborted as stale-head partial evidence; its original protocol and remote abort marker are preserved. E0b (`EVIDENCE_FIX_FINAL_VALIDATION_PROTOCOL.md`) completed all three cells successfully at `2026-12-25T10:53:43Z rc=0` on exact candidate `5d3290b19cc8612434f968c2cc21cdc1bded59da` with reference main `e8d5a5eb630f2d5bec5af9e4e760f6be57b3d33f`. Its summary SHA-256 is `b7d5560a5f384af8f58b7390e458f3a82a28a646526334d575ef5c37b60f975e`; raw evidence is `/var/tmp/pding/a7/runs/e0b-5d3290b1-n64-s20270144-46`.

After E0b ended, #690 merged at `2026-12-25T10:58:57Z` as `d3c9e41bd7da1ccadf5bc9b3b615d7eac2f7833a`, changing `src/mansio_v1/mailbox.py` and adding readiness code. E0b is therefore not cited as integrated-head validation. E0c is a new prospective protocol on integrated main `d3c9e41bd7da1ccadf5bc9b3b615d7eac2f7833a`, not a retroactive amendment or rerun. E0/E0b seeds and cells are not repeated.

## Execution and frozen cells

Lambda10 only through `slot.sh`, cores 0-11, nice 10, gate ON, fresh exact-head archive and run root, outer bound 900 s. The exact candidate and archived main source hashes are recorded before launch. If main advances before launch, stop and re-freeze; after launch, report only the pinned head and disclose later integration separately. No model calls or paid routes. Other formal candidates remain held.

Fixed order; maximum three; fresh seeds:

| order | N | seed | K | H | fault | poll_s | cap_s | lease_ms |
|---:|---:|---:|---:|---:|---|---:|---:|---:|
| 1 | 64 | 20270147 | 2 | 0 | none | 0.02 | 120 | 8000 |
| 2 | 64 | 20270148 | 2 | 0 | crash | 0.02 | 120 | 8000 |
| 3 | 64 | 20270149 | 2 | 0 | pause | 0.02 | 120 | 8000 |

All use `mansio`, uniform arrival, default work/window/max-attempt settings (2 s / 20 s / 3), and 768 tasks. `validate_evidence_fix.py` retains all raw artifacts with `keep=True`.

## Pass, stop, and claims

Each cell must drain with 768/768 verified, zero wrong/missing/dependency/double-ACK counters, no abort/forced cleanup kill, valid expected outputs and event hash, and no temporary-output leftovers. Normal must have zero errors. Crash must record SIGKILL/respawn; pause must record SIGSTOP/SIGCONT. Fault errors, reclaims, and stale-ACK rejections are disclosed. Any failure stops later cells; no retune, repeat, replacement seed, or extra cell.

X4 covers byte-identical integrated production source versus archived main and retained FULL/WAL/fence/lease/ACK tests, not power loss or other filesystems. X3 is measured/disclosed, not a veto. This validates artifact integrity and fault recovery only; it is not a scale, readiness, elasticity, K-association, or general-superiority result. Resource-aware 2048/4096 and intra-/inter-project/mixed scaling need a separate exact-head protocol.
