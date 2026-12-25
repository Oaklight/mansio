# N1 offline handoff outcome

Branch: `research/n1-handoff-20261225`  
Scope: `research/handoff/**` only; no production or paper-repository edits.  
Execution: X1 offline deterministic scripted adapters; no model/live calls.  
Formal status: **not run** on lambda10/A7. Live follow-up is protocol-only.

## Result

- 32 cells: durable and matched manual arms across seven scenarios, seeds 11
  and 29, plus two detection controls at both seeds.
- Both cross-harness directions complete with 7/7 required-state bits, zero
  transcript leakage, zero duplicate durable commits/ACKs, and verified CAS
  artifacts.
- Durable double-launch, graceful-release, lease-expiry, crash-after-effect,
  and stale-resume cells have no duplicate committed result/ACK or lost
  successor. Crash-after-effect disclosure includes two adapter invocations
  and one pre-commit external-effect repetition.
- The matched manual relay shows one duplicate committed effect and ACK in
  each double-launch and stale-resume cell; durable counterparts show zero.
- Transcript positive control is detected; missing-channel mutant fails
  completion with its runtime error preserved.
- A repeat matrix is cell-for-cell identical; see `determinism.txt`.

The analyzer reports H_N1.1/H_N1.2 offline support and the H_N1.3 matched
distinction. This is a bounded deterministic mechanism result, not live-model
evidence, a speed/superiority claim, or a first-of-kind claim. Manual graceful,
lease-expiry, and crash cells match on the measured outcomes; that mixed result
is retained rather than presented as universal manual failure.

## Targeted validation

`PYTHONPATH=src:. python -m unittest research.handoff.tests.test_handoff -v`

Result: 6 tests passed in 3.220 s (`unittest.log`). The environment did not have
pytest installed; the tests use standard-library unittest and remain pytest
discoverable for CI.

## Validation status / next steps

Offline validation is complete. The formal lambda10/A7 run completed under slot
`N1-724-89ef877f`; its verified evidence is preserved under `results/formal/`.
No further A7 launch is authorized by this outcome PR. The eligible live
cross-harness trial remains a separate prospective protocol in `PROTOCOL.md`;
it has not been launched and requires scientific token/call/time metrics,
provider backoff, and no paid expansion.

## Formal follow-up evidence

See `FORMAL_OUTCOME.md` and `formal-outcome.json` for the independently
verified lambda10/A7 outcome from the read-only coordination copy. The offline
raw evidence above remains unchanged.
