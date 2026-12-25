# E0c integrated-head evidence validation: PASS on pinned head (2026-12-25)

## Provenance and scope

Protocol: `EVIDENCE_FIX_INTEGRATED_VALIDATION_PROTOCOL.md`. Exact formal candidate `6c05f26926281670454136dc78c60e279447ce7e`; archived reference main `d3c9e41bd7da1ccadf5bc9b3b615d7eac2f7833a`. Candidate tree SHA-256 `2a200420634d8c7b9592729dbc5bc1b009755d20906e49050d9d0d2da13a44d9`; candidate and reference production-source SHA-256 both `9498298f78c444cb217fcb022afd1e3047d993d20199b91355c2e760e7a3b2ff`. Exact-archive full remote suite: 287 passed, 1 skipped. Archive manifest: lambda10 `/var/tmp/pding/a7/trees/e0c-6c05f269.provenance.sha256`.

Slot `e0c-6c05f269-n64-s20270147-49`: start `2026-12-25T11:11:19Z`, end `2026-12-25T11:13:33Z rc=0`; cores 0-11, nice 10, gate ON. Raw evidence: `/var/tmp/pding/a7/runs/e0c-6c05f269-n64-s20270147-49`. No formal children remained. This validates artifact integrity, correctness, and fault recovery on the pinned integrated head; it is not a scale/readiness/elasticity/K-association or general-superiority result.

## Frozen cells

| seed | fault | end | verified | wrong / missing / dep / double ACK | errors | artifact | fault evidence |
|---:|---|---|---:|---|---|---|---|
| 20270147 | none | drained | 768/768 | 0 / 0 / 0 / 0 | none | valid | no fault injected |
| 20270148 | crash | drained | 768/768 | 0 / 0 / 0 / 0 | none | valid | SIGKILL shard0 with 32 in-flight at 10.046 s; respawn at 15.049 s |
| 20270149 | pause | drained | 768/768 | 0 / 0 / 0 / 0 | none | valid | SIGSTOP with 32 in-flight at 10.050 s; SIGCONT at 22.080 s |

All expected outputs parsed, event hashes matched, and no temporary outputs remained. Campaign status is `complete`; no extra cell or retune occurred.

## Disclosed recovery and X3 observations

- Crash: 32 reclaims, 800 durable claim rows, 76 claims without an ACK record, zero stale-ACK rejections. Harness-derived `counts.never_claimed=44` is **not** an authoritative unresolved-task count: final rows are 768/768 ACKed and in-flight claims can be absent from collected memory.
- Pause: 32 multi-claim tasks, 32 reclaims, and 32 stale-ACK rejections; fencing rejected stale ACKs and all tasks verified.
- Ready-wait p95: 1.131 s normal, 6.071 s crash, 4.760 s pause. E0c did not preregister an A5 sustained-latency gate; no sustained scale claim is made.
- CPU/verified-task: 19.282 ms normal, 15.697 ms crash, 15.041 ms pause; peak sampled RSS sums: 105/108/108 MiB. Fault-cell snapshots are not matched performance arms. X3 is disclosed, not a veto.

## Evidence hashes

- `summary.json`: `83cd85eeb6821e1b8de8ffe7f69bcc30fb483c377f39c6bb499c167bdedf2968`
- `provenance.json`: `9e7d7981213a889478b8c244acb3377c3ceff0a9c88033949020db18857f775e`
- final remote manifest: `74d5ab196acc2434c351eb82047f6a8b1d00b4a6f502bdca8332bf5110069605`
- normal cell JSON: `89f1c1ae8c95fc5bdbff2589af49b10b9345caff9ab4da222e06ce55398ce71e`
- crash cell JSON: `ef0a9d80bbe6b79d1d1e12ceee2ee25e608887d1d9508ba70aac580b848e9e0e`
- pause cell JSON: `efcf09911f6a110e652e0eeff3581cb903a71cc53f16c5399add48f400ef035b`

## Integration and review boundary

E0b passed on `5d3290b`; E0c separately passed after integrating readiness main `d3c9e41`. Later main advances are not silently rebased into either formal head. The results commit after `6c05f269` changes documentation and removes one unused test import only; it does not alter the executed shard/runner/validator code. CI and targeted tests are required on the final PR head. No additional independent X4 review of #663 is claimed or inferred; the owner waiver is not a PASS. FULL/WAL/fence/lease/ACK tests are retained, with no power-loss or other-filesystem claim.
