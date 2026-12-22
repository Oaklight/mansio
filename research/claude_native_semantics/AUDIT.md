# Independent audit — live three-arm + R1 results (`898decb`)

**Date:** 2026-12-21
**Auditor:** Claude Code session (`research/claude-native-team-arms`, PR #630)
**Peer branch audited:** `research/claude-native-three-arm` PR #631 (draft/unmerged)
**Commits:** harness/protocol `7ed88c5`; preflight + live source `ee1ebe3`
(`dirty=false` in all six arm configs); results/report `898decb`.
**Raw archive audited:** `/tmp/mansio-claude-native-raw/arms/<arm>/`
(mode 0700; 115 files across six arms).
**Verdict:** Main **A: FAILED (strict rubric)**; **B: PARTIAL**;
**C: FAILED**. R1 recovery probes: **A incomplete/budget-exceeded**,
**B failed (task dead, no ACK)**, **C failed (budget-exceeded, validation/stale
fence, no ACK/report)**. PR #631 remains draft/unmerged.

## Method (independent, read-only)

- Re-parsed raw JSONL transcripts for A/C (lead + 3 subagent files, deduped by
  `message.id`, scanning every tool fragment), B raw call stdout and per-call
  transcripts, recovery raw/pre-kill files and events. Did not rely on peer
  `analysis.json` for counts.
- Verified all 115 redaction-manifest entries: original SHA-256 matches raw
  archive and sanitized SHA-256 matches committed results (0 mismatches).
- Live-fetched every URL recursively present in evidence/artifacts/reports
  (A 25, B 37, C 14, A recovery 4, C recovery 5) with `curl -L`, all commits
  with `curl`/`git ls-remote`, and all source-path raw URLs where derivable.
- Ran the shared `validate_result` on all evidence files; checked report rubric
  elements; sampled 25%+ of evidence findings (`A 5/18`, `B 7/26`, `C 2/8`)
  and checked salient terms against fetched source text.
- Verified CI/draft status, secret scan (`OK`, 488 tracked files), no
  `$HOME` in committed results, raw-dir mode 0700.

## Independently recomputed main-arm metrics

| Arm | Turns | Tokens | Cost USD | Wall s | Budget | Evidence | Report |
|---|---:|---:|---:|---:|---|---|---|
| A native | 51 | 759,485 | null | 375.828 | **exceeded** (tokens > 750k) | 7 files; T4 integrity defect | exists, 5 elements |
| B Mansio | 49 (8 calls) | 278,164 | 1.96486 | 521.031 | within | 7/7 valid; 8/8 ACK | exists, 5 elements |
| C hybrid | 50 | 771,112 | null | 170.396 | **exceeded** (tokens > 750k) | T2 wrapper invalid, T3 present; 0 ACK | missing |

- A tools: Agent 3, Bash 41, TaskCreate 8, TaskUpdate 17, SendMessage 1;
  models `muse-spark-bf16`; 4 transcripts.
- B: 8 raw calls, all `is_error=false`, `permission_denials=[]`,
  authoritative `message.model=muse-spark-bf16` 8/8 (stdout `modelUsage`
  `muse-spark-open` recorded separately); events have 8 claim/model_call/renew/
  artifact_publish/ack, 7 message_send, 0 stale/validation errors; artifact
  hashes match event digests 8/8. Worker overlap 3/3 P1+P2.
- C tools: Agent 3, Bash 48, TaskCreate 8, TaskUpdate 1, SendMessage 0;
  models `muse-spark-bf16`; hybrid events 4 claim, 1 release, 4 validation
  errors, 1 stale fence, 0 ACK/artifact. Workers' P1+P2 overlap 0/3.
- A worker overlap 0/3 (alpha T1/T2 P1, beta T3/T4 P1, gamma T5-T7 P2).

## Audit findings (disagreements/corrections to peer report)

### 1. Arm A T4 contains fabricated placeholder commits; peer citation audit misses them

- A `T4_durability_primitives.json` repository `commit` values contain
  non-SHA placeholders with fabricated tails:
  - temporalio/temporal:
    `862ffdcd8720e8a3d1234567890abcdef12345678` (41 chars; real tag prefix
    `862ffdcd8720...` plus fabricated suffix);
  - nats-io/nats-server:
    `0045630c9d65a1b2c3d4e5a6f7a8b9c0d1e2f3a4b5` (42 chars; real tag prefix
    `0045630c9d65...` plus fabricated suffix).
  T4 `notes_markdown` admits “Temporal commit placeholder uses tag prefix”.
  T4 also uses `verified HEAD main 2026-12-10` as a commit value.
- Peer `citation_audit.py` only checks 40-char lowercase hex commits
  (`COMMIT_RE = ^[0-9a-f]{40}$`), silently skips invalid placeholders and
  short/free-text commit values, and reports `bad_commits=0` (A check list only
  8 of 15 repo entries). This is an undercount, not confirmation.
- A report says “All commits pinned via GitHub API; code paths curl --fail
  verified (see T1-T4)” while T4's report URL
  `.../temporal/v1.34.0-170.0/service/history/historyEngine.go` is HTTP 404,
  T4 has 3 temporal paths 404 even at the real `8e93...` commit, and 12
  distinct source paths return 404 (strict per-entry check: 9 direct 404 +
  13 unresolved placeholder/short-commit paths; peer cross-commit check:
  12 404 + 6 unresolved). The report assertion is false.
- Impact: A cannot be FULL (full requires 0 fabricated citations and citation
  audit pass). Under the protocol rubric applied to the delivered evidence +
  report, T4 is not valid verified evidence and the delivered bundle contains
  fabricated placeholder commit citations plus a false verification claim =>
  **A = FAILED**. If one restricts the failed clause to `report.md` text only,
  A would be PARTIAL with major citation defects; either way it must not be
  reported as a clean partial success.

### 2. Frozen OUTPUT_SCHEMA vs shared validate_result mismatch

- `workload.OUTPUT_SCHEMA` permits `messages[].recipient` =
  `lead|coordinator|peer`; shared `research/background/swarm.py:validate_result`
  accepts only `COORDINATOR`, `*AGENTS`, `AUDITOR`, rejecting `lead`.
- Under shared validator: A T1-T4 each have 1 error (`message 0 has unsupported
  recipient`); C T3 and A/C recovery R1 evidence fail the same way. B's
  `coordinator` recipient passes; B 7/7 valid. C T2 is an invalid wrapper
  (`evidence` object, findings lack required fields) and fails separately.
- This harness defect caused C hybrid validation/publish failures and affects
  formal validation of A T1-T4/C T3/R1; peer report discloses it, but peer
  `analysis.json` should not be read as “A 7/7 under deployed validator”
  without the protocol-schema caveat.

### 3. Recovery budget_exceeded inconsistency

- A_recovery and C_recovery `resume_wait.budget_exceeded=true` with breach
  `tokens 179158 > 150000` / `157289 > 150000`, and `REPORT.md` states
  budget_exceeded; but `recovery_summary.json`, `run_summary.json` and
  `analysis.json` top-level `budget_exceeded` remain `false` (harness did not
  propagate resume watchdog result). Correct before citing recovery totals.

### 4. Recovery probe evidence summary

- A: claimed before kill=true; SIGKILL pid 2167988; wait 2s; resume 16 turns/
  179,158 tokens >150k cap; evidence JSON exists (validator recipient error),
  report missing; 3 partial raw files; `unknown_cost`/`unknown_tokens=true`.
- B: claimed at claim; SIGKILL pid 2169894; wait 12s; worker-2 attempt2/fence2
  call 23,988 tokens/$0.16932 then `stale_fence`; attempt3/fence3 26,283
  tokens/$0.175975 then `stale_fence`; task `dead`, no ACK/artifact, wall
  252.363s. `unknown_cost=true`. Raw-call filename collision overwrote the
  first call raw file; only second transcript preserved; events preserve both
  usage records (audit limitation).
- C: no claim observed before 60s fallback kill; SIGKILL pid 2173643; wait 12s;
  resume 13 turns/157,289 tokens >150k cap; later hybrid claim by alpha,
  validation error `recipient lead`, `stale_fence` lease_expired; evidence JSON
  exists, report missing, task still claimed; 7 partial raw files;
  `unknown_cost`/`unknown_tokens=true`.
- No recovery arm completed ACK + report + artifact within caps.

### 5. Prompt/sanitization provenance note

- A raw/sanitized prompt SHA matches config `prompt_sha256` (`55d6107f...`).
- C raw prompt matches config (`93e80234...`), but committed sanitized
  `prompt.txt` SHA differs (`b5dd7865...`) because deterministic redaction
  replaced the home path with `$HOME` in the embedded CLI path. This is expected
  sanitization, not tampering; record original hash.

### 6. Citation audit results (independent)

- A: 25 recursive URLs; 1 HTTP 404 (Temporal `v1.34.0-170.0/.../historyEngine.go`
  in T4 evidence and report). 15 repo commit entries: 8 valid 40-hex commits
  HTTP 200; 2 fabricated placeholders; 4 valid short prefixes; 1 free-text
  `verified HEAD` (short/free-text resolve via `git ls-remote` to real commits,
  but are not pinned full SHAs). Source paths: peer reports 12 404 + 6
  unresolved; strict per-entry check 9 direct 404 + 13 unresolved; all 12
  distinct peer 404 paths independently confirmed 404 (3 T4 temporal paths
  checked at real `8e93...` commit).
- B: 37 URLs all 200; 12 unique full commits all 200; 44 path entries: 33 200,
  5 file 404, 6 unresolved directories (`peer 5+6`); report explicitly notes
  404s/refactors and gaps. No fabricated URL/commit found.
- C: 14 recursive URLs all 200; 2 commits 200; 6 paths: 5 200, 1 404
  (`src/ray/gcs/gcs_server/gcs_actor_manager.cc`); T2 wrapper invalid, T3
  present; no report.
- Claim sample: all sampled source URLs 200 except A T4 404; fetched source
  terms matched sampled claims; no additional fabricated claims beyond A T4
  placeholder commits found.

### 7. Privacy/redaction/CI

- 115/115 manifest original + sanitized SHA-256 verified; raw archive mode 0700;
  no `$HOME` in committed results; secret scan OK (488 tracked files).
- PR #631 draft/open at `898decb`; CI `verify` SUCCESS + GitGuardian SUCCESS.
  Leave draft/unmerged.

## Final classifications

| Run | Classification | Basis |
|---|---|---|
| A native | **FAILED (strict rubric)** | fabricated placeholder commit strings in T4 evidence + false report verification claim + 404 report URL + 12 distinct 404 paths; token cap exceeded; lead fallback evidence generation for T5-T7. If report-only reading: PARTIAL with major citation defects. |
| B Mansio | **PARTIAL** | 7/7 valid evidence, 8/8 ACK + artifacts, within caps, 3/3 overlap, 0 bad URLs/commits; 5 source-path 404 + 6 unresolved paths prevent full citation-audit pass; report discloses limits. |
| C hybrid | **FAILED** | 0 ACK/artifact, no report, <7 valid evidence (T2 wrapper invalid); 4 validation errors + 1 stale fence + token cap. |
| A recovery | **FAILED/incomplete** | claim observed/kill/resume but token cap exceeded; evidence exists, report missing; top-level budget flag inconsistent. |
| B recovery | **FAILED** | reclaim attempts stale-fenced with 10s lease < call; task dead, no ACK/artifact; raw call filename collision limited transcript preservation. |
| C recovery | **FAILED/incomplete** | no pre-kill claim (60s fallback), resume token cap exceeded, validation + stale fence, task still claimed, no report. |

No Mansio-superiority claim is supported by this bounded n=1 single-host run;
B is the only main arm within caps with complete ACK/artifacts and 3/3 overlap,
while A/C overran the token cap and C failed coordination/validation. Results
are preliminary to paper integration and require the corrections above.

## Required corrections before paper/canonical citation

1. Update `citation_audit.py` to flag non-40-hex/placeholder commit fields (and
   report skipped-invalid counts); rerun A/B/C citation audit and update
   `citation_audit.json`, `ANALYSIS`, `REPORT.md`, `docs/research/EVIDENCE_MATRIX.md`,
   `docs/research/EXPERIMENT_LOG.md`, and paper draft PR #17; do not silently
   rewrite raw evidence.
2. Correct A T4 placeholder commits/report “all commits pinned” assertion in a
   new documented correction commit (preserve original raw/results); record A
   classification as FAILED (strict) or clearly qualified.
3. Fix/annotate recovery top-level `budget_exceeded` propagation in summaries/
   analysis (A/C true on resume).
4. Keep PR #631 draft/unmerged; preserve raw archive/hashes; no Lambda10 load.

## Addendum — re-audit of correction commit `a980302` / paper PR #17 `95319d9`

**Date:** 2026-12-21 (follow-up re-audit)
**Peer engineering HEAD:** `a98030261b6658b996178d33f7d58ec27fefe976`
**Paper draft PR #17 head:** `95319d9e357cd3e45745fb1ef06a3bc9bd2d8178`
**Verdict:** Audit corrections confirmed; classifications unchanged:
**A FAILED, B PARTIAL, C FAILED**; R1 A incomplete/budget-exceeded, B failed,
C failed/budget-exceeded. PR #631 remains draft/unmerged.

Verified:
- `a980302` changes only `REPORT.md`, `citation_audit.py/json`,
  `analysis.json`, `EVIDENCE_MATRIX.md`, `EXPERIMENT_LOG.md`; raw/sanitized
  per-arm result artifacts unchanged.
- Reran `citation_audit.py` from an isolated archive: matches committed
  `citation_audit.json` exactly. A: 7 invalid commit strings of 15 checked
  across 12 unique repo entries, 1 bad URL, 12 bad source paths, 6 unresolved;
  B: 0 invalid, 0 bad URLs, 5 bad paths, 6 unresolved; C: 0 invalid, 0 bad
  URLs, 1 bad path. New `invalid_commits` field flags placeholders and
  short/free-text values.
- `analysis.json` recovery entries annotate overall `budget_exceeded=true` for
  A/C with raw initial-phase `false` + `resume_wait=true` preserved; REPORT and
  canonical docs explain non-propagation bug and schema/validator defect.
- Exact-HEAD checks: 7 scoped tests pass; ruff clean; secret scan OK (488
  tracked files); artifact verification OK (13 manifests); PR #631 CI `verify`
  pass (56s) + GitGuardian pass; draft/open unchanged.

Minor documentation corrections still required before paper integration/merge:
1. `analysis.json` A `candidate_classification` string says “plus 12
   invalid/short/free-text commits”; actual is **7 invalid commit strings of 15
   checked across 12 unique repo entries** (12 also matches bad source paths).
2. Paper draft PR #17 `95319d9` still labels itself “pre-audit” and says
   “independent engineering audit pending”/results `898decb` in the
   `CLAUDE_NATIVE_THREE_ARM_RESULTS.md` title/first bullet and in the
   `NATIVE_HYBRID_EVALUATION_FRAMING.md` update, despite later audit-complete
   sections; update those lines to audit-complete / `a980302` before merging
   paper docs.

**Resolution (final quick check):** engineering `becca755` changes only the
`analysis.json` A classification string to “7 invalid/short/free-text commit
strings of 15 checked across 12 unique repo entries”; paper draft PR #17
`ae4a6c2` updates `CLAUDE_NATIVE_THREE_ARM_RESULTS.md` title/status to
independently audited (raw results `898decb`, corrections `a980302`),
`NATIVE_HYBRID_EVALUATION_FRAMING.md` to audited/audit complete, and
`RQ_EVIDENCE_MATRIX.md` §6; historical pre-audit EXPERIMENT_LOG entries remain
as chronology. Engineering CI `verify` pass (52s) + GitGuardian pass; tests 7
passed, ruff clean, secret scan OK (488), artifact verification OK (13);
PR #631 draft/unmerged; manuscript `arxiv/` untouched. Both minor corrections
resolved; classifications remain **A FAILED, B PARTIAL, C FAILED**.
