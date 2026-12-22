# Claude-native / Mansio / hybrid matched study — iteration 2 report (bounded n=1)

Protocol: [`../iteration2/PROTOCOL.md`](../iteration2/PROTOCOL.md) (v3,
preregistered and peer-audited PASS before attempt 2).
Frozen harness commit: `7bfddfb` (preflight commit `e087f70`; live source head
`e087f70`; clean worktree). Preflight:
[`preflight/preflight_result.json`](preflight/preflight_result.json)
(pass=true; print/interactive/persistent-worker `message.model` all
`muse-spark-bf16` for requested `sonnet`; clean tree at `7bfddfb`; permission
and persistent-session gates pass).
Raw local archive (mode 0700):
`/tmp/mansio-claude-native-raw/iteration2/`. Sanitized copies below include
original/sanitized SHA-256 in each `redaction_manifest.json`.

Iteration-1 results under `../results/` remain immutable. Attempt 1 of this
iteration (HEAD `6516248`) is preserved separately and superseded; see
[`../iteration2/ATTEMPT1_SUPERSEDED.md`](../iteration2/ATTEMPT1_SUPERSEDED.md)
and `/tmp/mansio-claude-native-raw/iteration2_attempt1_superseded/`.

## Outcome summary (bounded n=1; single run per arm)

| Arm | Wall (s) | API turns | Tokens | Reported cost (USD) | Evidence valid | Report | Proposed classification |
| --- | ---: | ---: | ---: | ---: | --- | --- | --- |
| A native Agent Teams | 441.621 | 45 | 703,436 | 3.91851 (has_unknown_model_cost=true) | 8/8 (T1–T7 + T8 JSON) | report.md 4,778 chars, 5 sections | **PARTIAL** (quality/provenance defects; zero invalid commits/URLs) |
| B Mansio | 412.599 | 56 | 764,452 | 4.59696 | 7/7 literature valid; missing T8 | none | **FAILED** (no report; T1–T7 valid; token cap breach stopped T8 publish) |
| C hybrid | 657.319 | 46 | 756,822 | unknown (null) | 2/7 (T2, T4) | none | **FAILED** (Mansio publish/ACK not used; token cap exceeded) |

All authoritative transcript `message.model` identities were `muse-spark-bf16`
(B raw stderr still shows the known `muse-spark-open` banner/unrecognized_model
warning; banner/modelUsage is not authoritative). Synthetic `<synthetic>`
assistant events skipped: 0 in A/C main arms (A_recovery skipped 1). Caps main: 900 s, 80 turns,
750,000 tokens, $8, 12 CLI invocations, 3 research workers.

Per-arm notes:
- **A:** 3 Agent, 34 Bash, 8 TaskCreate, 17 TaskUpdate, 2 SendMessage calls.
  All T1–T7 and T8 evidence files passed the shared contract. Citation audit:
  12 unique URLs all HTTP 200; 14 commit strings checked = 6 valid full commits
  (HTTP 200) + 8 exact `unverified`; 0 invalid/bad commits; 31 source paths
  checked = 4 HTTP 404 (Temporal paths) + 23 unresolved because their repo
  commit is `unverified`. Report includes comparison matrix, citation table,
  design lessons, Related Work notes, gaps/limits, but labels the table
  "Verified Citations" while marking commits unverified and states "All
  commits marked unverified", which contradicts the 6 valid commit entries in
  evidence. This is a report-fidelity/citation-quality defect, not a fabricated
  commit string. Proposed **PARTIAL** (minor unresolved/broken citations and
  report inaccuracy).
- **B:** 4 persistent model contexts (worker-1..3 + lead); 8 model calls
  (`new`, `new`, `new`, `resume`, `resume`, `resume`, `resume`, `new`), all
  `Bash`-only `claude -p` sessions. T1–T7 all ACKed via Mansio mailbox with
  valid contract evidence. The lead T8 synthesis call returned in 2 turns /
  47,148 tokens / $0.39734 (138.35 s) and brought the arm total to 764,452
  tokens > 750,000 cap; the watchdog flagged the breach immediately after the
  call and `_run_b_lead` refused to publish/ACK T8. No report.md artifact was
  delivered. Strict rubric failure clause ("no report") applied; the evidence
  stage itself was 7/7 valid.
- **C:** native team used hybrid CLI to claim 6 tasks (T1 claimed twice, T2,
  T3, T4, T6), 2 releases, 1 stale fence (alpha T2), 0 publish/ACK, 0
  artifacts. Two valid evidence files (T2, T4) were written directly to
  `evidence/` without Mansio publish/ACK. Wall 657.3 s, `budget_exceeded=true`
  (756,822 > 750,000 tokens). No report.

## Recovery probe (R1, scripted SIGKILL; caps 300 s / 20 turns / 150,000 tokens / $2)

| Arm | Claimed before kill | Wall (s) | Turns / tokens | Cost | R1 evidence valid | Outcome |
| --- | --- | ---: | ---: | ---: | --- | --- |
| A | true | 244.041 | 4 / 45,274 (resumed) | 0.24277 reported; unknown killed phase | no (missing) | **FAILED**: resumed session hit 240 s timeout; tmux pane shows model API retry/network wait ("Waiting for API response · will retry in 3m 42s"), an environment/API interruption before evidence completion |
| B | true (killed_at_claim) | 218.385 | 5 / 32,296 (worker-2) | 0.23014 worker-2; killed worker-1 attempt unknown | yes (artifact JSON) | **PASS**: worker-1 SIGKILLed at claim; lease expired, worker-2 reclaimed fence 2, heartbeat renewed (final rev 66), ACKed valid R1 evidence; `unknown_cost/tokens=true` recorded for killed attempt |
| C | **false** | 134.092 | initial 6/60,016; session total 12 / 150,522 | unknown | yes (evidence file) | **FAILED**: kill fired before hybrid claim observed, so crash-reclaim after claim was not actually tested; resumed session delivered valid R1 evidence (ACKed attempt 1 by hybrid-alpha) but exceeded token cap by 522 tokens (`watchdog_breaches: tokens 150522 > 150000`) |

## Citation audit (all sanitized results)

`citation_audit.json` (HTTP checks 2026-12-21):

| Arm | URLs | Bad URLs | Commits/invalid | Unverified | Paths checked | Bad paths | Unresolved paths |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| A_native | 12 | 0 | 14 / 0 | 8 | 31 | 4 | 23 |
| B_mansio | 34 | 0 | 13 / 0 | 0 | 34 | 1 | 1 |
| C_hybrid | 10 | 1 | 4 / 0 | 0 | 10 | 4 | 0 |
| B_recovery | 4 | 0 | 1 / 0 | 0 | 3 | 0 | 0 |
| C_recovery | 2 | 0 | 1 / 0 | 0 | 2 | 0 | 0 |
| A_recovery | 0 | 0 | 0 / 0 | 0 | 0 | 0 | 0 |

No invalid commit strings or fabricated 40-hex placeholders appeared in any
delivered evidence this iteration (contrast iteration 1 A). Broken paths/URLs
remain quality defects; unresolved paths are attributable to commits marked
`unverified`.

## Diagnosis separation (harness/schema vs quality vs protocol)

Fixed before attempt 2 (peer-audited PASS at `ee2abe6` / `7bfddfb`):
- Single shared contract (`evidence_contract.py`) copied to each run dir,
  strict wrapper `kind`/task/project, messages/subtasks presence, recipient
  allowlist, repository fields, commit format; postrun requires validated
  literature/R1 evidence JSON and rejects `report.md` as a substitute.
- B persistent `claude -p` sessions (`--session-id`/`--resume`), per-call cost
  delta with session-id-checked state, unique raw call filenames, per-call
  caps aligned to arm totals, lease heartbeat during calls, recovery budget
  flag propagation, synthetic-event skip, C hybrid wrapper hiding harness
  paths (raw and sanitized prompt hashes match for A/C main).
- Attempt-1 harness defect found and fixed before attempt 2: B
  `call_timeout_s` stayed 300 s after turn limit was raised to 80 and wall cap
  to 900 s; attempt-1 B had 6/9 calls time out at 300 s. Fixed to 880 s main
  (300 s recovery); attempt 1 superseded and raw-preserved.

Remaining protocol/agent outcomes in attempt 2:
- A: all evidence valid, report delivered, but quality/provenance defects
  (4 broken paths, 23 unresolved, inaccurate "all unverified" report claim).
- B: evidence stage 7/7 valid via real Mansio mailbox; token cap breach during
  T8 blocked report delivery.
- C: durable state not used for publish/ACK; only 2 evidence files; token cap.
- Recovery: B reclaim+ACK succeeded; A timed out during API/network retry
  interruption; C kill occurred before claim and resume exceeded token cap.

Measurement limits disclosed:
- Native C cost is null/unknown (no cost-state event); A cost 3.91851 is
  reported with `has_unknown_model_cost=true`; recovery killed-phase cost and
  tokens are unknown, not zero.
- B per-call limits equal arm totals; concurrent in-flight calls can overshoot
  before the between-call watchdog fires (observed at B T8, publish blocked).
- Scripted recovery kill cannot guarantee claim observation for every arm
  (C claimed_before_kill=false).

## Reproducibility / provenance

- Protocol freeze `7bfddfb`; preflight results `e087f70`; superseded preflights
  `preflight_superseded_7e01402` and `preflight_superseded_6516248` retained as
  historical records. Their manifest path strings predate relocation to
  `/tmp/mansio-claude-native-raw/iteration2_attempt1_superseded/preflight/`;
  `RELOCATED_MANIFEST_VERIFICATION.json` and `RELOCATION_NOTE.md` verify all
  8/8 raw files and 8/8 sanitized files per superseded preflight with matching
  original/sanitized SHA-256 (raw missing count 0). No raw data was fabricated
  or rewritten.
- Raw archive root `/tmp/mansio-claude-native-raw/iteration2` (mode 0700);
  sanitized results and per-directory `redaction_manifest.json` committed under
  `research/claude_native_compare/results_iteration2/`.
- `analysis.json` records per-arm metrics, citation-audit summaries, proposed
  classifications, and diagnosis separation. Independent peer live audit
  verdict is recorded in `analysis.json` / PR review after audit.

## Independent peer live audit

Independent read-only peer audit (`PR #603 crash-safe multi-agent runtime`)
passed at HEAD `5d3db72`: recomputed metrics, citation audit rerun matched
stored output, postrun contract revalidated (A 8/8, B 7/7 literatures,
C T2/T4 only, B/C recovery valid, A recovery missing), 108/108 live-arm
redaction manifest entries and 7/7 current preflight manifest entries verified,
raw archive mode 0700, no home/secret leaks, iteration-1 results unchanged,
and classifications A PARTIAL / B FAILED / C FAILED, R1 A FAILED / B PASS /
C FAILED agreed. Nonblocking provenance notes (superseded preflight manifest
relocation—now verified 8/8 raw and sanitized hashes in each relocated
directory; synthetic skip wording; banner model warning) are disclosed above.
