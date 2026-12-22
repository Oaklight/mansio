# Post-merge audit corrections (derived from immutable results; no rerun)

Date: 2026-12-22. Base: `main` after merged PR #631 and PR #632 (main at
`9479dde` when this corrective branch was created).

This follow-up PR corrects residual audit/reporting defects in the merged
iteration-1 and iteration-2 A/B/C study. **No live model arm was rerun.**
All raw archives and old result files remain byte-identical; corrections are
new derived artifacts under `research/claude_native_compare/corrections/`.
Old `results/citation_audit.json` and `results_iteration2/citation_audit.json`
are preserved unchanged. Machine-readable details are in
[`corrections.json`](corrections.json).

## 1. Per-entry commit/path binding (`citation_audit.py` fixed)

Defect: `extract_evidence` merged repository entries by repo name, and path
checks used the repo's combined commit list (cross-product), so a source path
could be checked against a different entry's commit, and duplicate repo entries
were collapsed.

Fix: each repository entry is now a distinct record with its own
commit/commit_status/ref/source_paths/entry_id/file/task_id. Entry IDs include
the arm-relative file path, so duplicate basenames across `evidence/` and
`artifacts/` remain distinct. Path checks use only that entry's own commit. Commit HTTP checks are deduplicated by
`(repo, commit)` while retaining entry bindings. Added
`tests/test_citation_audit.py`.

Corrected audit outputs (new files):
- `citation_audit_iteration1_per_entry.json`
- `citation_audit_iteration2_per_entry.json`

Old vs corrected summary (derived only; old files unchanged):

| Iteration / Arm | repo_entries (unique repos) | path checks | bad paths | unresolved paths | invalid commits |
| --- | --- | ---: | ---: | ---: | ---: |
| 1 A_native old | 12 (12) | 35 | 12 | 6 | 7 |
| 1 A_native corrected | 15 entries (12 unique) | 36 | 9 | 13 | 7 |
| 1 B_mansio old | 12 (12) | 44 | 5 | 6 | 0 |
| 1 B_mansio corrected | 14 (12) | 44 | 5 | 6 | 0 |
| 1 C_hybrid old/corrected | 2 (2) / same | 6 | 1 | 0 | 0 |
| 2 A_native old | 12 (12) | 31 | 4 | 23 | 0 |
| 2 A_native corrected | 14 (12) | 31 | 2 | 27 | 0 |
| 2 B_mansio old | 12 (12) | 34 | 1 | 1 | 0 |
| 2 B_mansio corrected | 14 (12) | 29 | 1 | 1 | 0 |
| 2 C_hybrid old | 4 (4) | 10 | 4 | 0 | 0 |
| 2 C_hybrid corrected | 5 entries (4 unique) | 10 | 4 | 0 | 0 |
| 2 C_recovery old/corrected | 1 (1) / 2 entries (1 unique) | 2 / 4 | 0 | 0 | 0 |

URL sets are unchanged. Invalid commit strings remain 7 in iteration-1 A and 0
elsewhere; they are now bound to their entry/file/task. The corrected audit
reduces false 404s caused by cross-commit checks (2 A iteration-2 bad paths
instead of 4) and reports more unresolved paths where the entry's own commit is
`unverified`.

## 2. Model provenance

Requested alias was `sonnet` for every arm. Authoritative per-response field is
assistant transcript `message.model` = `muse-spark-bf16` across print,
interactive, persistent worker, A/B/C main arms, and A/B/C recoveries. CLI
`modelUsage`/banner reports `muse-spark-open`; B raw stderr contains
`[claude-code:unrecognized_model] {"model":"muse-spark-open","query_source":"sdk"}`
(8 raw call files in B main, 1 in B recovery, identical in both iterations).
The banner/stderr warning is recorded separately and is not evidence of a
different response model. Details: `corrections.json` → `model_provenance`.

## 3. Synthetic-event skip scope

- Iteration-1 harness did not skip/count `<synthetic>` events. Committed raw
  snapshots contain 0 synthetic events in A/C main arms, and 1 zero-usage
  `<synthetic>` event in A_recovery and 1 in C_recovery; the old harness
  counted each as one assistant turn/model (`models` list included
  `<synthetic>`); token counts were unaffected (usage 0).
- Iteration-2 harness skipped them and recorded counts: A/C main 0; A_recovery
  1; C_recovery 1; raw snapshots agree. B arms use `claude -p` events, not
  native transcript aggregation (not applicable).
Details: `corrections.json` → `synthetic_skip_scope`.

## 4. Budget and unknown-cost semantics

- Main caps: 900 s / 80 API turns / 750,000 tokens / $8 / 12 CLI / 3 workers.
  Recovery caps: 300 s / 20 turns / 150,000 tokens / $2 / 4 CLI.
- Iteration-2 A_native: `budget_exceeded=false`, tokens 703,436;
  `gateway_cost_usd=3.91851` reported with `has_unknown_model_cost=true`
  (partial/flagged, not a fully verified cost).
- Iteration-2 B_mansio: `budget_exceeded=true` because tokens 764,452 > 750,000;
  `gateway_cost_usd=null`, `model_cost_usd=4.59696` (sum of per-call deltas);
  T8 response was not published after cap breach.
- Iteration-2 C_hybrid: `budget_exceeded=true` (tokens 756,822 > 750,000);
  cost unknown/null (`has_unknown_model_cost`/cost-state not available).
- Recovery: killed-phase usage/cost is unknown, not zero. Partial resumed-phase
  costs: A 0.24277 reported (`has_unknown`/killed phase unknown), B worker-2
  0.23014, C unknown/null. Iteration-1 raw recovery summaries had phase-level
  budget flags (`recovery.budget_exceeded=false`, `resume_wait.budget_exceeded=true`
  for A/C); annotated overall true in analysis. Iteration-2 propagates the flag
  (`C_recovery` recovery/resume_wait true; `A_recovery` timeout not budget).
Details: `corrections.json` → `budget_unknown_cost`.

## 5. Relocated raw manifests

Historical manifests under `results_iteration2/preflight_superseded_*` still
contain pre-relocation path strings. They were not rewritten. The
`verify_manifests.py` tool applies an explicit relocation mapping and reports
status without fabricating raw:
- all 8 `results` manifests: `verified`
- 7 `results_iteration2` manifests: `verified`
- `preflight_superseded_7e01402`: `verified_relocated` — 8/8 raw and 8/8
  sanitized SHA-256 match under `/tmp/mansio-claude-native-raw/iteration2_attempt1_superseded/preflight/9c080a83`
- `preflight_superseded_6516248`: `verified_relocated` — 8/8 raw and 8/8
  sanitized SHA-256 match under `.../preflight/456f0371`
Missing raw files, if any, are reported explicitly as `missing_not_reconstructed`;
no raw file was reconstructed. Output:
`manifest_relocation_verification.json`. Historical manifests unchanged.

## 6. Report classifications (final, deterministic rule)

Rule (`build_corrections.classify_main`): **FAILED** if literature_valid < 7,
report missing, or fabricated citations; else **PARTIAL** if report elements
< 5 or any bad/unresolved citation; else **FULL**. Failure clauses take
precedence over the partial clause.

- Iteration 1 (immutable independent-audit final): A **FAILED** (invalid commit
  strings), B **PARTIAL**, C **FAILED**.
- Iteration 2 final (independent live audit agreed): A **PARTIAL** (7/7
  literature valid, report 5 elements; corrected audit 2 bad paths/27
  unresolved/citation quality defects), B **FAILED** (7/7 literature valid but
  no report delivered; strict no-report failure clause), C **FAILED** (2/7
  literature valid, no report).
- Recovery: A **FAILED** (timeout, no evidence); B **PASS** (fence-2 reclaim +
  valid ACK, killed-attempt cost unknown); C **FAILED** (kill before observed
  claim; 150,522 > 150,000 token cap).
Details: `corrections.json` → `report_classifications`.

## Files and immutability

New corrective artifacts:
- `corrections/AUDIT_CORRECTIONS.md`
- `corrections/corrections.json`
- `corrections/citation_audit_iteration1_per_entry.json`
- `corrections/citation_audit_iteration2_per_entry.json`
- `corrections/manifest_relocation_verification.json`
- `research/claude_native_compare/citation_audit.py` (fixed)
- `research/claude_native_compare/verify_manifests.py` (new)
- `research/claude_native_compare/build_corrections.py` (new)
- tests: `tests/test_citation_audit.py`, `tests/test_verify_manifests.py`,
  `tests/test_corrections.py`

Unchanged: all files under `research/claude_native_compare/results/` and
`research/claude_native_compare/results_iteration2/` (including old
`citation_audit.json`, reports, raw sanitized transcripts, manifests), and all
local raw archives under `/tmp/mansio-claude-native-raw/` (mode 0700).
