# E0b final-head evidence-fix validation: PASS on pinned head (2026-12-25)

## Provenance and scope

Protocol: `EVIDENCE_FIX_FINAL_VALIDATION_PROTOCOL.md`, including its documented prelaunch re-freezes. Exact candidate `5d3290b19cc8612434f968c2cc21cdc1bded59da`; archived reference main `e8d5a5eb630f2d5bec5af9e4e760f6be57b3d33f`. Candidate tree SHA-256 `7ea9c173af28e340602263e6b6eabc2a9f75ab2a136a4c0a684707ab53d79506`; candidate and reference production-source SHA-256 both `64200c6c859a26102ba67c854a4103a43e421da7bc85466b39756e027e5c0c53`. Exact-archive full remote suite: 276 passed, 1 skipped.

Slot `e0b-5d3290b1-n64-s20270144-46`: start `2026-12-25T10:51:29Z`, end `2026-12-25T10:53:43Z rc=0`; cores 0-11, nice 10, gate ON. Raw evidence: lambda10 `/var/tmp/pding/a7/runs/e0b-5d3290b1-n64-s20270144-46`. No formal children remained and the A7 lock was free after exit. This is an artifact-integrity/correctness/fault-recovery result only, not scale, readiness, elasticity, K-association, or general-superiority evidence.

## Frozen cells

| seed | fault | end | verified | wrong / missing / dep / double ACK | errors | artifact | fault evidence |
|---:|---|---|---:|---|---|---|---|
| 20270144 | none | drained | 768/768 | 0 / 0 / 0 / 0 | none | valid | no fault injected |
| 20270145 | crash | drained | 768/768 | 0 / 0 / 0 / 0 | none | valid | SIGKILL shard0 with 32 in-flight at 10.004 s; respawn at 15.009 s |
| 20270146 | pause | drained | 768/768 | 0 / 0 / 0 / 0 | none | valid | SIGSTOP with 32 in-flight at 10.006 s; SIGCONT at 22.044 s |

All expected outputs parsed, event compressed-byte hashes matched, and no temporary outputs remained. The campaign status is `complete`; all three preregistered cells passed and no extra cell was run.

## Disclosed recovery and X3 observations

- Crash: 32 reclaims, 800 durable claim rows, 73 claims without an ACK record, zero stale-ACK rejections. The harness-derived `counts.never_claimed=41` is **not** an authoritative unresolved-task count: final rows are 768/768 ACKed and in-flight claims can be absent from the collected in-memory list.
- Pause: 32 multi-claim tasks, 32 reclaims, and 32 stale-ACK rejections; fencing rejected the stale ACKs and all 768 tasks verified.
- Ready-wait p95 was 1.639 s normal, 5.625 s crash, and 5.225 s pause. The E0b pass rule did not require the A5 sustained-latency threshold; no sustained scale claim is made.
- CPU/verified-task was 18.631 ms normal, 15.661 ms crash, and 13.471 ms pause; peak sampled RSS sums were 103/106/106 MiB. Fault-cell CPU accounting includes only retained snapshots and is not a matched performance comparison. X3 is disclosed, not used as a veto.

## Evidence hashes

- `summary.json`: `b7d5560a5f384af8f58b7390e458f3a82a28a646526334d575ef5c37b60f975e`
- `provenance.json`: `1e29adcc398530132220d5f6ec2c6fbf64388fbe6f579c9277827d1d14678ba4`
- final remote manifest: `d89998bdc622306d0ca715fa19445260c70c4c3ded0cb3da42e332b4d15ac9f9`
- normal cell JSON: `9bce1ebadfe742314064af4c5314f89f0674b5e30e6aad235330039ad6891d01`
- crash cell JSON: `40dcf9bc5cf75287fc63c0298a55e4a465bc04f3c6d351fd847d399355b2aab7`
- pause cell JSON: `7e4cebf31fb77a5c74d37ec8b730a71c9173c9ecb944ea0d9cf2ba8486a38e2f`

## Integration boundary

#689 and #691 merged after launch but before E0b ended; their changed files are outside the E0 executed path. #690 merged after E0b ended at `2026-12-25T10:58:57Z` as `d3c9e41bd7da1ccadf5bc9b3b615d7eac2f7833a` and changes `src/mansio_v1/mailbox.py` plus readiness code. Therefore this PASS is pinned to `5d3290b` and is **not** claimed for integrated readiness. `EVIDENCE_FIX_INTEGRATED_VALIDATION_PROTOCOL.md` separately freezes fresh-seed E0c cells on integrated main; original E0/E0b protocols and evidence remain unchanged.
