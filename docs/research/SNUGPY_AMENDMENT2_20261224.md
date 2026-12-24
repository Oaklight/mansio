# SnugPy P1 — Amendment 2 (2026-12-24)

Status: `进行中` (fixes written and offline-tested; verification on lambda10 and re-review pending). This amendment changes
no verdict definition, no arm, no budget, no gate threshold and no frozen table: `p1_matrix.py` is unchanged and its pin
`dcec2b00528a2d931910fec46d58b0cc97a1308f9787287e3a97eb26677e8fed` (SNUGPY_P1_PROTOCOL.md section 8) still applies.

## Trigger
1. Independent exact-head review of the PR #666 head `03298f02` (FAIL) found six important defects: (a) `p1_report` accepted
   incomplete, crashed or dry cells and trusted the mutable per-cell `cell_checks.json`; (b) the final/T4 phase cut off T4
   finalists at `drain_s + 3600 s`, shorter than one T4 job and far shorter than two serial D2 finalists; (c) the API key could
   still reach outputs through exception text in Stage D live and in `lane_probe`; (d) the T2 dev module list, the held-out kit
   and the committed held-out record were not pinned by the P1 manifests; (e) `MANSIO_ALLOW_LOCAL_SMOKE=1` bypassed the
   lambda10 host guard for live runs; (f) live Stage D did not enforce the 2-request cap or zero-rate routes.
2. The first live P1 cell (run `p1-cells1`, then `p1-cells2`, adapter `03298f02`) exposed one more live-only defect before any
   model call was made in attempt 1: `run_snugpy.run` constructed `FakeModel(backend.universe())` in process mode and
   `LiveBackend` has no `universe()`. After that fix the second attempt completed the full live path (see
   SNUGPY_P1_E2E_20261224.md).

## Data status at the time of this amendment
- One live cell completed: label `p1-D0-A1-n1-s11`, run `runs/p1-cells2` on lambda10, under adapter `03298f02` and the
  unchanged matrix pin `dcec2b00…`. It made 144 free-route flash calls (all status 200), 160,643 tokens, 0 accepted
  proposals, 0 oracle jobs, 0 verified results; `stop_reason=max_explore`, 827.4 s.
- **No P1 gate and no P1 readout was evaluated before this amendment.** No result was reported to the paper.
- Because the amendment changes the adapter sources, every manifest written before it (including `p1-cells2`) hashes
  different `adapter_sources` than the live files. The report fails closed on that mismatch by design. The completed cell is
  therefore **pilot/E2E evidence only**; it is excluded from P1 gate evaluation and no gate is claimed from it.
- New run label for cells run after this amendment: the launcher run id uses the prefix `p1b-…` (`P1_RUNID=p1b-<name>`).
  Cell labels are unchanged (`p1-{difficulty}-{arm}-n{agents}-s{seed}`): the report's mandatory-label set is still the 30
  `p1-…-s11` labels, and a second seed would be `-s12`. Only the runs directory name carries `p1b-`.

## Addendum (review of `80bbcee`, same day, still before any P1 gate evaluation)
The independent review of `80bbcee` found four more adapter defects; all are fixed in the same amendment:
- `p1_report.report` no longer loads events for a cell whose events are missing (a crashed launch fails the gates instead of
  raising `FileNotFoundError`); readouts (`cells`, equal-wall/budget, A1-vs-n) come only from live matrix cells, so dry runs
  and unexpected labels never enter them; an unexpected cell label is an integrity failure.
- `run_snugpy.run` waits for agent processes still finishing their last task before treating the drain as empty.
- `run_p1` returns a non-zero exit code (5) for `final_cap`, halt stops, in-flight/unstarted oracle work, or a live oracle
  thread, and the launcher requires a normal stop reason (`wall|max_explore|token_budget|oracle_budget`); the matrix stops
  before the next cell and the launcher cleanup removes the session and `/dev/shm` tree.
- Every manifest pins the committed P0 `metrics.json`, `noise-s0/s1.json`, `baseline-patch.json`, `heldout-record.txt` and
  `heldout-baseline.json`, and the report requires the manifest baseline to equal the committed P0 baseline.
- Stage D key scan now runs as soon as the agents are dead (inside the `finally`), writes the marker immediately and makes
  `run_d` exit non-zero on a hit.
- The test fixture that triggered the repository and GitGuardian secret scan is built from parts; no credential-shaped literal
  remains.

## Changes (all adapter code, tests and docs; `p1_matrix.py` untouched)
1. `p1_report.py`: every subdirectory of the runs dir is considered; a directory without manifest, summary, events and
   ledger is an incomplete attempt; a dry manifest is refused in a live report; mandatory first-seed matrix completeness
   (all 30 `p1_matrix.cells()` labels) is checked; only normal stop reasons with nothing in flight / no oracle thread alive
   pass; per-cell gate inputs are RECOMPUTED from `events.jsonl` / `ledger.jsonl` / `summary.json` and
   `cell_checks.json` is no longer trusted; `--heldout-record` must be byte-identical to the committed P0 record.
2. `run_p1.py` + `p1_report.py`: every manifest now records sha256 of `protocol/regrtest_dev.txt`, of `heldout/*.py`
   and of `research/v1_scale/results/snugpy/p0/heldout-record.txt`; the report verifies the live files equal these pins.
3. `run_snugpy.py`: the final phase budget is `drain_s + finalize_k * (TIER_CAP_S["T4"] + LEASE_MARGIN_S) + 600 s`; hitting
   it sets `stop_reason="final_cap"`; build trees are not dropped while an oracle worker thread is still alive
   (`oracle_threads_alive_at_end` in the summary).
4. `live_agent.py`, `stage_d/agent_d.py`, `lane_probe.py`: transport/library exceptions are logged by class name only; a
   failed governed call is still logged as `model_call` with `status=null` so G7 settles == calls; `lane_probe` validates the
   key charset like the launcher; Stage D live scans its scratch outputs for the key value before cleanup.
5. `hostguard.py`: `MANSIO_ALLOW_LOCAL_SMOKE` no longer bypasses `require_lambda10`; the live agent and `lane_probe` refuse
   the flag in live mode.
6. `stage_d/run_d.py`: live runs require `--limit` in {1, 2} and zero-rate routes only (owner's free-routes / no paid
   budget-expansion constraint).
7. `live_backend.py`: `candidate_profile` applies member deltas in canonical member order (the candidate hash is
   order-independent).
8. `protocol/p0_baseline.sh`: `setsid -w` (exit status propagation).

## What this amendment does NOT change
- No budget, wall cap, request bound, token bound, gate (G1–G10), threshold, arm, topology, seed, route allow-list or
  verdict definition. The 30/25/35/10 weights remain `未确认`; Pareto stays primary.
- Rejection reasons for T0-rejected proposals are still not logged (the E2E showed 20/20 proposes rejected, 0 accepted).
  Diagnosing that needs a separate amendment and is not applied to the cell already collected.
