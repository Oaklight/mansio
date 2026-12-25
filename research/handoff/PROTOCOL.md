# N1 prospective protocol — frozen before formal data

Status: frozen for the offline mechanism implementation on 2026-12-25. The
formal lambda10/A7 run and live cross-harness trial have **not** been launched.
Any later formal run must use this frozen matrix or a newly frozen amendment;
failed/invalid cells are never silently replaced.

## Frozen hypotheses

- **H_N1.1:** with only durable record fields and verified artifact references,
  a different-kind harness reaches oracle-verified completion with zero lost
  required-state bits and zero private transcript/session bytes transferred.
- **H_N1.2:** after crash, lease takeover, double launch, or stale resume,
  pre-commit repetition is disclosed, stale ACK/commit is rejected, and no
  duplicate committed result/ACK or lost successor occurs.
- **H_N1.3:** the durable arm is distinguishable from the matched manual relay
  under double launch and stale resume. A matching or better manual result is a
  retained negative/mixed result and narrows the claim.
- **H_N1.4:** claim only the narrow semantic distinction in `DESIGN.md`; no
  first-of-kind or workflow-service-stack claim.

## Offline arms, cells, and seeds

Seeds are exactly **11 and 29** for every cell. Scenarios are exactly:

1. `direction_ab` — two steps, CLI/alpha to session/beta.
2. `direction_ba` — two steps, session/beta to CLI/alpha.
3. `double_launch` — same-recipient CLI/session launch race.
4. `graceful_release` — stop before invocation, fenced release, session reclaim.
5. `lease_expiry` — crash before invocation, reclaim after 100 ms lease.
6. `crash_after_effect` — crash after adapter invocation before journal commit,
   then session reclaim after 100 ms lease.
7. `stale_resume` — session successor commits after lease expiry; stale CLI
   original must be fenced.

The offline matrix runs durable and matched-manual arms for all seven scenarios
and both seeds. Two additional durable controls run at both seeds:
`transcript_control` (positive detection) and `missing_state_mutant` (required
failure). The offline run is X1-only dry evidence, not the formal lambda10 run.
No model calls are permitted in these cells.

## Metrics and acceptance

For every cell report: oracle-verified completion; seven required-state bits;
transcript-leakage count; duplicate committed effects and ACKs; stale-ACK
rejections; orphan/lost tasks; recovery delay versus the 100 ms lease bound;
artifact integrity; adapter invocations and pre-commit external-effect
repetitions; injected mechanical handoff latency; and all errors. Report every
cell and seed, including invalid and negative cells.

A clean completion requires final step equal to the frozen expected step, 7/7
required-state bits, verified CAS bytes, one oracle-verified final result, zero
transcript channels, zero duplicate committed effects/ACKs, and zero lost
successor. H_N1.1 is supported offline only if both normal direction groups
meet that acceptance rule. H_N1.2 additionally requires a stale rejection in
`stale_resume` and no duplicate committed result/ACK or lost successor in any
fault cell. H_N1.3 requires the manual double-launch and stale controls to show
duplicates while the durable counterparts do not. If this does not hold, report
the negative/mixed result; do not retune to obtain a pass.

The transcript control must have nonzero synthetic leakage and the missing
mutant must fail completion or lose required state. A control that does not
detect its intended condition is a harness failure and stops the run.

## Stop rules and raw output

Stop on the first unexpected harness exception, invalid source pin, lost
required state outside the declared missing mutant, transcript leakage in a
non-control durable cell, duplicate durable committed effect/ACK, lost/stable
successor, artifact verification failure, or any attempt to make a live call.
Do not rerun, retune, substitute a seed, expand paid scope, or delete a failed
cell to obtain a pass. Preserve raw JSON and SHA-256 manifests under
`research/handoff/results/`; the analyzer summary is derived, not a replacement
for raw evidence.

## Formal lambda10/A7 follow-up

Formal deterministic cells are eligible only on lambda10 through the exclusive
A7 slot (`/var/tmp/pding/a7/slot.sh`) assigned by coord-core. The follow-up
`formal_runner.py` requires the exact lambda10 host, a matching real slot
ancestor, `MANSIO_A7_WINDOW_GO=N1-724-<slot-tag>`, positive `A7_MAX_WAIT_S` and
`A7_MAX_RUN_S`, the exact frozen commit and offline raw SHA-256, and a fresh
`/var/tmp/pding/a7/raw/n1-724-<slot-tag>` root. It reuses the frozen 32-cell
matrix, writes per-cell raw JSON, `raw.json`, `formal-summary.json`, and
`SHA256SUMS`, and stops on the first non-clean cell. Direct/unslotted invocation,
a tag mismatch, a commit/source mismatch, an existing root, or a wrong host
fails closed before cells start. No formal run is authorized by the offline PR
itself; coord-core must confirm the exact tag/window first.

After merge, with `<slot-tag>` supplied by coord-core and `<merged-sha>` the
merged commit, the exact future command is:

```bash
MANSIO_A7_WINDOW_GO="N1-724-<slot-tag>" A7_MAX_WAIT_S=300 A7_MAX_RUN_S=600 \
  /var/tmp/pding/a7/slot.sh "N1-724-<slot-tag>" -- \
  env PYTHONPATH=src:. taskset -c 0-11 nice -n 10 \
  python -m research.handoff.formal_runner \
  --slot-tag "<slot-tag>" --source-commit "<merged-sha>" \
  --source-pin "$(sha256sum research/handoff/results/offline-raw.json | cut -d' ' -f1)" \
  --output-root "/var/tmp/pding/a7/raw/n1-724-<slot-tag>"
```

The outer cap is 600 seconds; the slot supplies the exclusive lock. The command
is documentation only and has not been run. Raw evidence stays under the stated
A7 output root; no model/live/paid/rate/secret input is used.

## Eligible live cross-harness follow-up — separate protocol

The owner directive in issue #724 makes a prospective live CLI-agent to
OpenAI-compatible chat-worker trial eligible without rate-file certification,
but it does not authorize paid expansion. This live trial is not run here.
Before launch, verify a fresh eligible A7 window with coord-core and use the
same frozen task/workload and matched manual baseline. Stop one CLI agent
mid-task and finish from the durable record plus content-addressed artifact
references alone; do not copy its session/transcript. Use the same model and
token budget for both arms. No silent fallback, hidden rate/budget file, secret,
or rate value may enter the repository.

Record scientific input/output/total tokens, model-call count, per-call and
end-to-end wall time, recovery/handoff latency, provider request IDs where
available, and all errors for every attempt. Enforce hard call/token/time caps
before each call and after responses; never silently exceed them. Use bounded
exponential provider backoff with jitter for 429/5xx/timeouts, honoring
`Retry-After`, with a finite attempt cap and explicit failure rather than a
silent model/provider fallback. Preserve historical raw evidence and report
invalid/negative cells. The live result remains separate from the deterministic
mechanism result and is reported only if it actually ran.
