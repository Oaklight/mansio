# SnugPy P1 — Amendment 6 (2026-12-24): explore-task lease 300 s; a stale claim never kills an agent

Status: prospective amendment before any gate evaluation. `p1_matrix.py` unchanged (pin `dcec2b00…`); no gate, threshold,
budget, arm, prompt (v2), module list or verdict change.

## Evidence that triggered it
In `p1b-cells4` (adapter `896f6fc`), the A2 cell (1 agent, D0, prompt v2) ended with `stop_reason=agents_exited`,
`in_flight_at_stop=["x.30"]`, `agent_exit_codes=[1]`. `ag0.out` shows: one model call returned 502, the agent released the
task, but the claim's 120 s lease had expired, so `MailboxQueue.release` raised `PermissionError: stale claim on 'x.30':
lease_expired`; that exception was not caught and the agent process exited, which the runner reports as a failed cell. No
model text or key was involved; all oracle jobs of that cell had succeeded.

## Change (adapter only)
1. Explore-task lease `AGENT_LEASE_MS` 120 s -> 300 s (6 turns x up to 120 s model timeout + backoff); passed to the live
   agent as `live["agent_lease_ms"]`.
2. `run_snugpy.safe_release` / `safe_done` wrap release/ack: a `PermissionError` from an expired lease is logged as
   `stale_release` / `stale_ack` and the agent continues. `claim()` already requeues expired claims, so the task is not lost
   to the matrix; the duplicate is visible in the readouts (duplicate rate / claim denials).

## Data status
- `p1b-cells4` A1 completed before the change and is pre-amendment evidence; A2 was aborted by this defect; A3/A4 did not run.
  The 1-agent D0 group is rerun as `p1b-cells5` under this amendment. No gate or readout was evaluated before it.
