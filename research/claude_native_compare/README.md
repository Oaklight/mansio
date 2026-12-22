# Claude-native vs Mansio vs hybrid matched study

Predeclared protocol: [`PROTOCOL.md`](PROTOCOL.md) (v2, 2026-12-21; iteration
1 results under `results/`, immutable). Iteration 2 (v3 protocol, harness
fixes) is preregistered in [`iteration2/PROTOCOL.md`](iteration2/PROTOCOL.md)
with diagnosis in [`iteration2/DIAGNOSIS.md`](iteration2/DIAGNOSIS.md); its
outputs go to `results_iteration2/` with report
[`results_iteration2/ITERATION2_REPORT.md`](results_iteration2/ITERATION2_REPORT.md),
analysis `results_iteration2/analysis.json`, and citation audit
`results_iteration2/citation_audit.json`. Attempt 1 was superseded and kept
locally mode 0700; see `iteration2/ATTEMPT1_SUPERSEDED.md`. Superseded
preflights carry `RELOCATED_MANIFEST_VERIFICATION.json` / `RELOCATION_NOTE.md`.
Post-merge audit corrections (per-entry commit/path binding, model provenance,
synthetic skip scope, budget/unknown cost, relocated manifests, final
classifications) are derived without rerunning live arms in
[`corrections/AUDIT_CORRECTIONS.md`](corrections/AUDIT_CORRECTIONS.md) and
`corrections/corrections.json`; old results remain immutable.

This directory contains the executable harness for the matched three-arm
literature/repository coordination study:

- **A (`A_native`)** — Claude Code native Agent Teams (interactive TUI in tmux,
  named teammates, Task tools, SendMessage).
- **B (`B_mansio`)** — Mansio v1 SQLite WAL Mailbox leases/fences/ACKs and
  LocalCas artifacts; three `claude -p` worker contexts plus one lead context.
- **C (`C_hybrid`)** — one native team using native messages/tasks for
  intra-team coordination plus real Mansio (via `hybrid_cli.py`) for durable
  cross-project ownership, leases, fences, dependencies, ACKs, and artifacts.
- **R1** — bounded crash/reassignment probe per arm (`run_recovery.py`).

Freeze gate: protocol, workload, harness, tests, preflight, redaction, watchdog,
and analysis config are committed before live runs. Preflight must pass on the
exact committed HEAD (`model_equal`, lead+teammate Bash, clean tree) before any
live run; preflight results are recorded under `results/preflight/`.

## Commands

```bash
ruff check research/claude_native_compare research/background
python -m pytest -q research/claude_native_compare/tests/test_claude_native_compare.py

# iteration 2
python -m research.claude_native_compare.preflight \
  --raw-root /tmp/mansio-claude-native-raw/iteration2/preflight \
  --out-dir research/claude_native_compare/results_iteration2/preflight
python -m research.claude_native_compare.run_arms --arm A \
  --run-dir /tmp/mansio-it2-a/run \
  --out-dir research/claude_native_compare/results_iteration2/A_native

python -m research.claude_native_compare.preflight \
  --raw-root /tmp/mansio-claude-native-raw/preflight \
  --out-dir research/claude_native_compare/results/preflight

python -m research.claude_native_compare.run_arms --arm A \
  --run-dir /tmp/mansio-arm-a/run \
  --out-dir research/claude_native_compare/results/A_native

python -m research.claude_native_compare.run_recovery --arm A \
  --run-dir /tmp/mansio-arm-a-recovery/run \
  --out-dir research/claude_native_compare/results/A_recovery
```

Raw native transcripts are copied to mode-0700 local directories outside git;
committed transcripts are sanitized with `redact.py` and recorded with original
and sanitized SHA-256 in the redaction manifest. Do not run live arms until
protocol re-audit PASS.

R1 methodological fixes and the preregistered small matched recovery
comparison (native cross-session messaging vs Mansio durable mailbox) are
under [`iteration3/`](iteration3/). The first four Buttercup live starts were
environment-invalid due a Bash permission harness defect (preserved in
[`results_iteration3/ITERATION3_REPORT.md`](results_iteration3/ITERATION3_REPORT.md));
the remaining four live starts completed on Buttercup only at frozen `7ea9689`
(seed 20261221): N K_claim/N K_handoff full; M K_claim failed budget_exceeded;
M K_handoff invalid probe (turn cap before kill). No Monolith live
reproduction or seed-variance claim; see
[`results_iteration3_followup/FOLLOWUP_REPORT.md`](results_iteration3_followup/FOLLOWUP_REPORT.md).
Remaining RQ2/RQ3 evidence gaps are audited in
[`docs/research/RQ2_RQ3_EVIDENCE_GAPS.md`](../../docs/research/RQ2_RQ3_EVIDENCE_GAPS.md).
