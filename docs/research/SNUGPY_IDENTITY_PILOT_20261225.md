# SnugPy candidate-identity cleanup and partial T1 pilot (2026-12-25)

Status: **partial evidence only**. No general candidate-identity, cross-arm size comparability, isolation, P1, or verified-yield pass is claimed. No model call or paid fallback was used. All build execution was on lambda10. A future cleanup-head pilot requires an explicitly assigned A7 window; none is launched or queued by this record.

## Exact heads and separation

- Pilot head: `46590ed1ec336295e717b2626ba7ee52f36ed2a3`.
- Offline cleanup head: `a73bc6367b2d7ed13b2cfab33cd47446f79b5c0b`.
- The pilot does **not** validate the cleanup head. The cleanup preserves legacy job-cache keys, separates workspace tags from job tags, rejects empty/malformed candidates, and accepts member-hash order independently of member order.
- Original pilot run ID: `snugpy-identity-final-pilot-46590ed`.
- Original artifacts remain at lambda10:`/var/tmp/pding/snugpy-identity-pilot-46590ed` and are copied read-only into `research/v1_scale/results/snugpy/identity-final-pilot-46590ed/`.
- Proposed fresh output path, checked absent and **not created**: `/var/tmp/pding/snugpy-identity-cleanup-a73bc636`.

## What the existing pilot actually recorded

`slot.log` records start `2026-12-25T09:51:04Z`, end `2026-12-25T10:00:01Z`, and `rc=120`. The wrapper cause is **unconfirmed**. The command attempted independent-a, independent-b, shared-a, and shared-b. Only the first three have complete retained T1 jobs; shared-b and top-level `results.json` are absent. Thus this is not a completed four-scope pilot.

| Scope | T1 result | Core stripped bytes | Core unstripped bytes | Native extensions bytes | Installed total bytes |
|---|---|---:|---:|---:|---:|
| independent-a | ok | 3,928,000 | 27,955,472 | 15,750,840 | 360,871,108 |
| independent-b | ok | 3,928,000 | 27,955,472 | 15,750,776 | 360,871,388 |
| shared-a | ok | 3,928,000 | 27,955,328 | 15,750,968 | 360,871,292 |

All three used candidate `13988fc7d54c122f5a74841f7050083364a2c384904840600aa3655d0633b2f6`, had equal 163-character installation-prefix lengths and identical profile specifications, and retained build/metrics hashes in `result.json`. The primary `core_stripped_bytes` value matches in these three builds. Other retained size fields still differ, so their cause and cross-scope comparability remain **unconfirmed**. Timing and RSS are single-pilot observations, not noise-controlled arm effects.

## Offline verification

On lambda10, an isolated application of the exact `46590ed1..a73bc636` diff ran the focused SnugPy assets/backend/baseline/D1/identity/partb/run tests: **132 passed, 1 skipped in 19.51s**. The final backend plus identity-archive selection also passed **15/15**. The archive test checks all 18 retained raw-file hashes, result/build/metrics hash pairing, candidate identity, equal prefix widths, the three-scope limit, and residual size differences. Its mutation test appends one byte to a copied log and fails as intended.

The broader dry-run P1 selection is not valid on lambda10: child agents refuse `MANSIO_ALLOW_LOCAL_SMOKE`, producing missing ledgers and secondary failures. This pre-existing host restriction is not represented as an identity-branch regression or as a passing suite.

The local commit hook did not execute because the repository has no `.pre-commit-config.yaml`; this is disclosed rather than counted as a hook pass. Targeted tests above were run explicitly.

## Required future pilot boundary

After an explicit A7 assignment only: pin the exact cleanup commit and a clean checkout; preflight the frozen SnugPy/P0 inputs and fresh output path; use no model route because this is a no-model T1 identity check; run all four scopes including shared-b; retain top-level results and wrapper status; and compare every retained size field. Allowed routes for any separate new SnugPy model run remain only `nemochonk-flash`, `ergo`, and `nano`, with no silent fallback or expanded paid budget. Until then, the old partial artifacts and this cleanup remain separate evidence classes.
