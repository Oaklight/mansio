# A7 shard-count diagnostic result: harness error, no K association (2026-12-25)

## Frozen execution

Protocol: `SCALE_K_DIAGNOSTIC_PROTOCOL.md`, exact head `e9e870ef332d6060b6ab7aa5da0ef6f2921c77f6`, base `b8c18bde551d84186f1b69e6cf08028db9bd40de`, seed 20270140. The first attempted archive contained pytest-cache files and failed provenance; it was preserved and not used. The formal run used a fresh exact-commit archive at lambda10 `/var/tmp/pding/a7/trees/kdiag-e9e870ef-exact`. Its diagnostic tree SHA-256 was `fb9a42c8fc8fd4efaa1344dea54d9b17f542770ce26a75a962bb4a7cf3c5d8d1`; the source hash was `380cbeba0c1394a55e7abc649839b644c9a58d53c154281d23b8f4d3f825395b`.

Slot tag `kdiag-e9e870ef-n4096-s20270140`: queued/start `2026-12-25T10:09:56Z`, end `2026-12-25T10:30:31Z rc=1`. Raw evidence is retained at `/var/tmp/pding/a7/runs/kdiag-e9e870ef-n4096-s20270140`; no child remained and both A7 and gateway disk locks were free afterward.

## Cells and verdict

1. **K=2 completed as a performance cell but was not clean/sustained.** End `infeasible_early`; 45,435/49,152 verified; 1,584 dead; ready-wait p95 72.370 s; claim-hit p99 18.086 s; CPU 39.078 ms/task. The dependency partition was 1,584 claimed-unresolved and 2,133 dead-descendant, with zero not-enqueued, ready-unexplained, or blocked-unresolved. `correctness_failure=false`; errors were 17,330 claim and 1,471 done `OperationalError`.
2. **K=4 is invalid evidence, not a performance result.** The runner result existed (46,752 verified, `infeasible_early`, zero wrong/missing/dependency/double-ACK counters), but the independent analyzer rejected `shard1.out.json`: one complete JSON object followed by a trailing `}`. Per the frozen protocol this is a harness/evidence failure and stops the campaign. These runner counters are retained only as diagnostic context and are not promoted to a valid cell summary.
3. **K=1 did not run.** No resume, repeat, replacement seed, or extra arm is permitted under the original protocol.

Final decision: `not_evaluated_incomplete`, **no K association**. The original failed A4 preflight and A5 N=4096 verdict are unchanged.

## Evidence hashes

- `summary.json`: `e7c2b175723e81605a0c2c0b8abbf18fd67445cefc9205157e9bf66185444f7f`
- final remote manifest: `b589393a928024dbb3d98d818d92031db93ae26011cab733f1ae50260b00ac1a`
- malformed K=4 `shard1.out.json`: `abe8bafede71d30c60d451ffbc37823c44ad209888c48b8f7763de190c0b224e`
- K=4 runner result: `0b7aa34df945656e0e8673c056ba0d29e173b981ebf725550c10c23a4656109a`
- K=4 cleanup record: `5a5dfde2f8cbf0b25556a76a98a4dc64e5220b2a17de12385ba8b2338d1067d4` (`group_empty=true`, `forced=false`)

## Concrete follow-up

The shard's periodic and SIGTERM dumps shared one temporary pathname; concurrent writers could corrupt the replaced output. The runner also silently skipped malformed outputs. A separate follow-up head serializes dumps, uses unique same-directory temporary files, and fails loudly on malformed output. That follow-up does not alter this archived head or authorize rerunning its cells. Any new scale experiment requires its own prospective protocol and exact-head validation.
