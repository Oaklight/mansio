# Iteration-2 attempt 1 (superseded before full A/B/C completion)

Date: 2026-12-21. Attempt 1 ran at frozen HEAD `6516248` (harness `ee2abe6`),
clean tree, after peer PASS. It is preserved as raw evidence but is NOT the
final comparison because a harness defect was found during the B run.

## Findings

- Arm A completed the bounded run: 46 API turns (unique message.id), 754,511
  tokens, 315.683 s wall, `budget_exceeded` (tokens > 750,000 cap), model
  `muse-spark-bf16`, gateway cost unknown (native transcript had no cost-state
  event; recorded as null, not zero). Post-run validation: 8/8 tasks present
  and contract-valid; report.md 4,162 bytes. Raw local archive:
  `/tmp/mansio-claude-native-raw/iteration2_attempt1_superseded/A_native`.
- Arm B was stopped by the 900 s wall watchdog with 3 valid ACKed tasks
  (T2/T3/T4) and 4 error/claimed tasks. Root cause: `_spawn_worker` and
  `_run_b_lead` still enforced a 300 s per-`claude -p` call timeout while the
  per-invocation turn limit had been aligned to 80 turns and the arm wall cap
  to 900 s. Six of nine B model calls timed out at 300 s while actively
  working (for example worker-2 T1 transcript had 19 unique assistant messages
  and 10 tool uses at timeout). This is a harness defect/asymmetry versus
  A/C's 900 s session wall, not an agent coordination result.
- Arm C and recovery probes were not run in attempt 1.

## Action

- Fix B call timeout to 880 s for main arms (within the 900 s wall cap) and
  record `call_timeout_s` in the B config; keep recovery call timeout at
  300 s under the 300 s recovery wall.
- Preserve attempt-1 raw outputs locally under
  `/tmp/mansio-claude-native-raw/iteration2_attempt1_superseded/` (mode 0700),
  including the sanitized A copy, and do not count attempt-1 results as final.
- Re-freeze, rerun exact-HEAD preflight, request peer re-audit PASS, then run
  full A/B/C + R1 once on the new frozen HEAD.
