# Protocol v2 re-audit — exact HEAD `7ed88c5` / preflight `ee1ebe3`

**Date:** 2026-12-21
**Auditor scope:** independent read-only audit of peer branch
`research/claude-native-three-arm` (PR #631, draft/unmerged) before live
three-arm literature runs.
**Verdict:** PASS for protocol v2 harness and exact-HEAD preflight; live arms
cleared to start after this audit. No live three-arm literature arms were run
by the auditor.

## Verified exact-HEAD state

- Harness commit: `7ed88c586d435a8eb5ecc9b9711f8ce420cee4ad`.
- Preflight results commit: `ee1ebe3cbb5419390da94f01eea1c80f41684edf`.
- `preflight_result.json`: `source_state.head=7ed88c5`, `dirty=false`,
  `tree_clean_gate_pass=true`, `pass=true`.
- Model equality: print and interactive authoritative `message.model` both
  `muse-spark-bf16` (banner/gateway identity `muse-spark-open` recorded
  separately).
- Permission/trust: interactive lead Bash 4 and alpha Bash 1 observed;
  print `returncode=0`, `is_error=false`, `permission_denials=[]`;
  `trust_dialog_seen=false`; wait `idle_stable`, no timeout/budget breach.
- Sanitization: zero literal home-path occurrences in
  `research/claude_native_compare` tracked files (including both preflight
  directories); print transcript path recorded as `$HOME/...`; manifest
  `sanitized_dir` relative; all 7 sanitized file SHA-256 values match the
  manifest; failed-attempt manifest updated.

## Blocking findings resolved

1. Preflight metadata home-path leaks sanitized in result and manifest.
2. Hybrid Arm C T8 executable: lead flow added
   (`next --agent lead --task T8_synthesis`, then publish with `--agent lead`);
   dependency gating tested; lead excluded from T1..T7 claims; recovery prompt
   includes `--agent`, `--task`, and `--lease-ms 10000`.
3. Arm B lead artifact ACL includes `lead`.
4. Recovery summaries/config/events record `unknown_cost=true`,
   `unknown_tokens=true`, reason, and partial files for A/B/C.
5. Hybrid `run_summary.json` merges native final metrics/tools/messages/task
   operations; Arm A summary carries authoritative final metrics.
6. Protocol §0.3 discloses cap calibration risk and native cost-cap
   enforcement asymmetry.

## Checks run by auditor

- Scoped tests (`research/claude_native_compare/tests`): 7 passed.
- Default repository suite: 174 passed, 1 skipped.
- Ruff on `research/claude_native_compare` and
  `research/background/swarm.py`: clean.
- `git diff --check`: clean.
- `scripts/scan_secrets.py --deny-env ROSETTA_API_KEY`: OK (363 tracked files).
- `scripts/verify_research_artifacts.py`: OK (13 manifests).
- PR #631 CI: `verify` pass (53s), GitGuardian pass.

## Non-blocking notes for live audit

- Latest preflight had `send_message_count=0`: alpha returned its result
  inline rather than via `SendMessage`. Under identical live flags,
  `SendMessage` was observed in earlier committed preflight `0dec753`
  (`alpha` SendMessage=1, preserved in branch history), and
  `TaskCreate`/`TaskList`/`TaskUpdate` plus `SendMessage` were observed in the
  independent interactive probe on PR #630. Live A/C audit must confirm actual
  `SendMessage` and task claim/ownership events in transcripts; preflight is
  not a `SendMessage` gate.
- The tiny preflight consumed 9 API turns / 85,783 tokens; 80-turn /
  750k-token main caps may trigger `budget_exceeded`. Overruns must be reported,
  not hidden.
- Native A/C `gateway_cost_usd` may be null/unknown; compare tokens only unless
  usable reported costs exist for both arms.
- PR #631 must remain draft/unmerged until live results and independent audit
  complete.
