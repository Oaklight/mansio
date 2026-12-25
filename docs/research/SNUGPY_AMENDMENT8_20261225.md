# SnugPy Amendment 8 — prospective T2-rejection census (2026-12-25)

Status: **owner-approved prospective amendment; implemented offline only**. No new P1 cell, model call, probe, smoke run, paid call, or A7 launch is authorized by this record. Historical `p1`/`p1b` data and verdicts are unchanged. The separate cleanup-head T1 observations are preserve-only and are not inputs to, or validation of, this amendment.

## Exact protocol identity

- New top-level run-label family: `p1c-…` (cell labels remain `p1-<difficulty>-<arm>-n<agents>-s<seed>`).
- New `p1_matrix.py` SHA-256: `98056ac620fe34e48394773a0245a28231170779df411b769eeb1fe4e80fbcf2`.
- Superseded historical pin retained for provenance only: `dcec2b00528a2d931910fec46d58b0cc97a1308f9787287e3a97eb26677e8fed`.
- Manifest fields: `protocol_label="p1c"`, one shared `run_label`, and `audit_sampling="census_eligible_noninfra_t2_rejections_v1"`.
- Live `run_p1` requires an explicit `--run-label` and an `--out` directory whose name equals it. `p1_launch.sh` defaults to a fresh `p1c-<UTC>` id and rejects any other label. A future explicit A7 window and all other live prerequisites remain mandatory.

## Approved sampling rule

For every new `p1c` (arm, difficulty) family, audit **100% of eligible final non-infrastructure T2 rejections**. The unit remains one completed non-infrastructure T2 audit per rejection. The false-reject rule remains `flips / completed audits <= 0.10`; `MIN_T2_AUDITS=5`, the A1 insufficiency exception, and the prohibition on infrastructure error leaking into negative evidence are unchanged. T2 accepts, manufactured failures, and infrastructure failures never enter the eligible rejection population or false-reject numerator/denominator.

A final rejection is recorded only after the existing timeout retry policy is exhausted and the result is non-infrastructure. Each receives a stable `<ns>:<ordinal>:<candidate-hash>` rejection ID. Exactly one linked audit is required. Missing, duplicate, orphaned, identity-mismatched, or infrastructure-only audit evidence fails census coverage; it is not silently replaced or dropped. An incomplete census makes `cell_checks.census_ok=false`, forces G9 false in the report, and returns runner rc=6 so the launcher stops before another cell. If the budget cannot finish the census, the family remains insufficient/fails under the existing rule.

The rerun retains the original verdict-blind T2 workspace procedure and separate audit job-key namespace. Proposal agent and rejection ID persist across timeout/infrastructure retries. Unique-candidate and exact-binomial uncertainty readouts may be reported separately but do not replace the frozen unit or threshold. No subsample is permitted under this amendment.

## Report and historical boundary

`p1_report` accepts only same-run, same-protocol `p1c` manifests with the new matrix pin and census sampling marker. Legacy or mixed manifests are refused with instructions to use the preserved historical report; they are never re-scored under Amendment 8. Every cell's census is recomputed from `events.jsonl`, not trusted from mutable `cell_checks.json`. The existing 30-cell integrity, adapter/P0/held-out pins, G6 evidence wrapper, G10 frozen calculation, and all other gates remain in force.

Existing D0/D1 archives, zero verified yield, historical G6 UNCONFIRMED, G9 insufficiency, G10/integrity failures, D2-unrun status, repeated-candidate size-shift blocker, and partial identity evidence are not repaired or reclassified by this amendment.

## Offline G10 and scale-ladder readiness

`protocol/p1_readiness.py` provides non-authorizing checks only:

- G10 readiness requires every eligible A3 `n>=4` cell and at least three distinct originating agents whose proposals link to their own non-reused T1 oracle claims. New job events carry `proposal_agent`; unattributed or misattributed events are insufficient. This does not replace the frozen `p1_matrix` G10 calculation.
- Ladder readiness evaluates 16, 32, and 128 separately. Every step requires a passing complete single-run `p1c` report with valid matrix/adapter/integrity/P0 pins, raw events for exactly the reported cells, freshly recomputed census and eligible-cell G10 evidence, matching start/run identities, an owner-approved gateway-capacity record, an owner-verified zero-rate price-file hash, `max_inflight` 1 or 2, sufficient verified active-agent capacity, and an explicit A7 assignment with sufficient `max_agents`.
- Caller-supplied G10 or census summaries are never substitutes for raw events and must match fresh recomputation. Missing, extra, malformed, stale, misattributed, or wrong-run events block readiness. Start events carry `run_label`; report cell checks carry cell seed for exact label binding.
- The checker always returns `launch_authorized=False`. It cannot allocate A7, authenticate external capacity/price attestations, verify prices, or launch work. Current live model/probe/smoke runs remain held because the owner has not verified the zero-rate price file. Real-agent mixed/heterogeneous definitions are maintained separately by a7-poll and are not redefined here.

## Validation boundary

Focused offline tests cover census scheduling and linkage, legacy behavior, missing/duplicate/orphaned/infra audits, retry provenance, agent-attributed G10, all ladder blockers, new/old pin separation, run-label and mixed-manifest rejection, report recomputation, incomplete cells, and launcher rc=6. Process-agent dry timing failures reproduced on the unmodified base are disclosed separately and are not represented as an Amendment-8 pass. Final exact-head results are recorded in the PR.
