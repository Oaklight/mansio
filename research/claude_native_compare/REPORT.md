# Claude-native vs Mansio vs hybrid matched study — results (independently audited; corrections applied)

Date: 2026-12-21. Protocol: [`PROTOCOL.md`](PROTOCOL.md) v2.
Harness freeze: `7ed88c586d435a8eb5ecc9b9711f8ce420cee4ad`.
Exact-HEAD preflight + live source: `ee1ebe3cbb5419390da94f01eea1c80f41684edf`
(clean worktree; `source.dirty=false` recorded in every arm config).
Independent protocol re-audit: PASS on `7ed88c5` / `ee1ebe3` (draft PR #631,
unmerged; CI verify + GitGuardian pass).

**No Mansio-superiority claim is made.** All results below are bounded,
single-host, n=1 task suite per arm, same model/requested alias/tools/caps.

## 0. Independent live audit verdict and corrections (2026-12-21)

Independent audit verdict: PR #631 comment `7925693124`; full report
`research/claude_native_semantics/AUDIT.md` on PR #630 head `15712cd`
(CI verify + GitGuardian pass). Final classification: **A = FAILED**, **B =
PARTIAL**, **C = FAILED**. R1: A incomplete/budget-exceeded; B failed (task
dead/no ACK); C failed/budget-exceeded. PR #631 remains draft/unmerged.

Audit corrections applied here without altering raw evidence:
1. **A fabricated/invalid commit strings:** T4 contains placeholder commits
   `862ffdcd8720e8a3d1234567890abcdef12345678` (41 chars) and
   `0045630c9d65a1b2c3d4e5a6f7a8b9c0d1e2f3a4b5` (42 chars), plus 12-char
   prefixes/free text in other A repo entries; the A report also falsely
   claims commits were pinned and paths curl-verified despite a 404 URL and 12
   404 source paths. `citation_audit.py` now flags all invalid/short/free-text
   commit strings (A: 7 invalid out of 15 commit strings across 12 unique repo
   entries; B: 0 invalid out of 12; C: 0 invalid out of 2). A is recorded as
   **FAILED** under the strict rubric.
2. **Recovery budget propagation:** harness recovery summaries recorded
   top-level `budget_exceeded=false` from the initial-phase variable even
   though `resume_wait.budget_exceeded=true` (tokens >150,000) for A and C.
   Raw summaries are preserved unchanged; `results/analysis.json` and this
   report annotate overall `budget_exceeded=true` for A/C with explicit
   initial/resume phase fields.
3. **Schema/validator harness defect:** frozen `OUTPUT_SCHEMA` allowed
   `messages[].recipient="lead|coordinator|peer"` while shared
   `validate_result` accepts only coordinator/worker-1..3/auditor. This affects
   formal validation of A T1–T4, C T3, and R1 evidence; C T2 is separately an
   invalid wrapper (only `evidence`/`findings` keys, missing required schema
   fields). Disclosed as a harness defect and a C failure cause; raw evidence
   is not rewritten.
4. **Prompt SHA:** C raw `prompt.txt` SHA matches config `prompt_sha256`
   (`93e80234…`); sanitized committed `prompt.txt` SHA differs
   (`b5dd7865…`) because redaction replaced a home path with `$HOME`. A raw and
   sanitized prompt SHA both match config (`55d6107f…`). Manifest records both
   hashes.

## 1. Matched configuration

- Installed Claude Code `2.1.352`; single host `pding-x1`; no Lambda10 load.
- All arms: 4 model contexts (3 research workers for T1..T7 + 1 lead/coordinator
  for T8), requested `--model sonnet`, `--safe-mode --strict-mcp-config`, tools
  Bash (+ native Agent/Task/SendMessage in A/C), fixed workload `workload.py`,
  caps: wall 900 s, 80 API turns, 750,000 tokens, $8.00 gateway cost, 12 CLI
  invocations. Recovery caps: 300 s, 20 turns, 150,000 tokens, $2.00, 4
  invocations. Watchdog polls usage and kills on breach.
- Preflight exact-HEAD evidence: `results/preflight/preflight_result.json`
  (`pass=true`, clean tree, authoritative `message.model=muse-spark-bf16` for
  print+interactive; banner `muse-spark-open` recorded separately; lead+teammate
  Bash observed; no trust dialog). Earlier failed preflight attempt is preserved
  as failed evidence in `results/preflight_failed_attempt_04016f47/`
  (`counted_as_success=false`). Latest preflight `send_message_count=0` (alpha
  returned inline rather than via SendMessage; prior committed preflight
  `0dec753` observed SendMessage=1; independent probe #630 observed native
  SendMessage/Task tools).
- Raw local archive (mode 0700): `/tmp/mansio-claude-native-raw/arms/<arm>/`
  (all six run outputs plus referenced B per-call transcripts). Committed
  results are deterministic-redacted copies with original/sanitized SHA-256 in
  each `results/<arm>/redaction_manifest.json`; no absolute user-home path
  appears in committed results; secret scan on tracked files OK.

## 2. Main three-arm outcomes (bounded n=1)

| Measure | A: Claude-native Agent Teams | B: Mansio mailbox/leases/artifacts | C: hybrid (one native team + Mansio) |
| --- | ---: | ---: | ---: |
| Source head / dirty | `ee1ebe3` / false | `ee1ebe3` / false | `ee1ebe3` / false |
| Model contexts | 4 | 4 | 4 |
| API turns | 51 | 49 (sum print `num_turns`) | 50 |
| Tokens total | 759,485 | 278,164 | 771,112 |
| Gateway cost USD | null/unknown | 1.96486 | null/unknown |
| CLI invocations | 1 interactive session | 8 `claude -p` calls | 1 interactive session |
| Wall s | 375.8 | 521.0 | 170.4 |
| `budget_exceeded` | **true** (`tokens 759485 > 750000`) | false | **true** (`tokens 771112 > 750000`) |
| Evidence tasks schema-OK / 7 | 7/7 | 7/7 | 1–2/2 present (5 missing) |
| Report exists / 5 elements | yes / all 5 | yes / all 5 | **no report** |
| All T1..T8 ACKed | n/a (native TaskUpdates + files) | **yes** (8 tasks + objective) | **no** (0 ACK, 0 artifacts) |
| Stale fences / validation errors | n/a / n/a | 0 / 0 | 1 / **4** |
| SendMessage / harness nudges | 1 / 0 | n/a / 0 | 0 / 0 |
| Workers completing P1 and P2 | 0/3 | 3/3 | 0/3 |
| Citation audit: bad URLs / bad commits / invalid commit strings / bad source paths / unresolved paths | 1 / 0 / **7** / 12 / 6 | 0 / 0 / 0 / 5 / 6 | 0 / 0 / 0 / 1 / 0 |
| Final independent-audit classification | **FAILED** | **PARTIAL** | **FAILED** |

Per-arm detail and structured metrics: `results/analysis.json`,
`results/citation_audit.json`, and each `results/<arm>/run_summary.json`.

### Arm A — Claude-native Agent Teams

- Lead created 8 native tasks (`TaskCreate` 8), spawned 3 named teammates
  (alpha, beta, gamma), used `TaskUpdate` 17 times, 1 `SendMessage`, 41 Bash
  calls across 4 contexts.
- All 7 evidence JSONs and T8 synthesis/report were written; report has all five
  protocol elements. Lead pane/transcript reports fallback evidence generation
  by the lead after teammate timeout; attribution should be checked in raw
  transcripts by the auditor.
- Multi-project overlap: assignments were alpha=T1/T2 (P1), beta=T3/T4 (P1),
  gamma=T5/T6/T7 (P2), so 0/3 workers completed both P1 and P2; P1 and P2 were
  active concurrently across different workers.
- **Budget breach:** watchdog killed the session at 375.8 s after tokens reached
  759,485 > 750,000 (51 turns < 80). This is reported as `budget_exceeded`, not
  hidden.
- Evidence metadata: T1–T4 `messages[].recipient="lead"` matches the frozen
  `OUTPUT_SCHEMA` (`lead|coordinator|peer`) but the shared background
  `validate_result` whitelist used by hybrid/B rejects it; protocol-required
  evidence fields are present in 7/7 tasks. This frozen schema/validator mismatch
  is a harness defect, recorded here and in the audit handoff.
- Citation audit: 25 unique URLs; 1 HTTP 404 URL appears in the delivered report
  (`raw.githubusercontent.com/temporalio/temporal/v1.34.0-170.0/service/history/historyEngine.go`);
  12 cited source paths returned 404 at pinned commits (Cadence 3, AutoGen 1,
  MCP 2, Ray 2, Temporal 4); 6 paths unresolved (no commit or directory).
  **Independent audit additionally found 7 invalid commit strings out of 15
  checked across 12 unique repo entries**: T4 placeholder commits
  `862ffdcd8720e8a3d1234567890abcdef12345678` (41 chars) and
  `0045630c9d65a1b2c3d4e5a6f7a8b9c0d1e2f3a4b5` (42 chars), plus 12-char
  prefixes and free text (`verified HEAD main 2026-12-10`) in T4–T7. The A
  report's claim that all commits were pinned via GitHub API and code paths
  curl-verified is contradicted by these entries and the 404 URL/paths. The
  independent audit classifies A **FAILED** under the strict rubric; raw
  evidence is preserved.
- Native advantages observed: simple native task creation/assignment and
  in-process teammate spawning; native shared task board; 1 SendMessage
  delivered. Limitations observed: token burn > cap, lead fallback work,
  overlapping-project coverage depended on lead assignment, source-path
  citation accuracy failures, gateway cost unavailable mid-run.

### Arm B — Mansio mailbox/leases/artifacts

- 3 headless worker processes + 1 lead context; 8 CLI calls total; all
  `claude -p` calls captured authoritative `message.model=muse-spark-bf16`
  (8/8) with persisted per-call transcripts.
- All 7 evidence artifacts + T8 synthesis markdown artifact published to
  `LocalCas`; 8 tasks + objective ACKed; 0 stale fence; 0 validation errors;
  7 message_send events; no T8 decomposition (fixed workload); wall 521.0 s;
  $1.96486 gateway cost; 278,164 tokens; within all caps.
- Multi-project overlap: worker-3 T1(P1)+T6(P2); worker-2 T2(P1)+T5(P2);
  worker-1 T3/T4(P1)+T7(P2) => 3/3 workers completed both projects.
- Citation audit: 37 unique URLs, 0 404 URLs, 0 bad commits, 5 404 source paths
  (Cadence 1, CrewAI 2, Temporal 2), 6 unresolved (directories/no commit).
- Limitation/finding: one `claude -p` raw-call filename (`agent-task-attempt1.json`)
  can be overwritten if the same worker re-claims the same task in recovery
  (observed in B recovery, where events list two model calls but one raw call
  file was preserved); events/usage remained recorded. Worker does not renew
  lease during a long model call (relevant to R1).

### Arm C — hybrid (one native team + Mansio cross-project state)

- 4 contexts; 50 turns; 771,112 tokens > 750,000 cap; watchdog killed at 170.4 s
  (`budget_exceeded=true`).
- Native tools: Agent=3, Bash=48, TaskCreate=8, TaskUpdate=1, SendMessage=0.
- Hybrid CLI events: 4 claims, 1 release, 1 stale fence, 4 validation errors;
  0 ACKed tasks and 0 artifacts; only T2/T3 evidence JSONs written (T2 has 0
  repositories; T3 has 2), no T8 report. Task states at kill: T2 claimed by
  beta, T3 claimed by alpha, T6 claimed by gamma; T1 released then pending;
  others pending.
- Failure causes (all recorded): (a) token cap breach; (b) interface/schema
  friction — `messages[].recipient="lead"` (permitted by frozen OUTPUT_SCHEMA)
  rejected by shared `validate_result` used by `hybrid_cli` (formal validation
  affects C T3 and R1; A T1–T4 are affected in the same way); (c) missing
  required finding fields in a teammate submission; (d) lease expiry
  (`stale_fence` for beta T2) while working; (e) only 1 TaskUpdate / 0
  SendMessage native coordination. In addition, C T2's evidence file is an
  invalid wrapper (only `evidence`/`findings` keys, missing required
  `task_id`/`kind`/`project`/`summary`/`repositories` schema fields), which is
  separate from the recipient-whitelist harness defect.
- This is a `failed` run under the rubric (fewer than 7 valid evidence tasks,
  no report); it is not evidence that Mansio durable state is useless — it
  exposes integration friction between the fixed native prompt schema and the
  background validator and the tight cap.

## 3. Recovery/reassignment probe R1 (bounded, exact procedure)

All recovery configurations record `unknown_cost=true`, `unknown_tokens=true`
and reason (SIGKILL may interrupt an in-flight model call) plus partial raw file
hashes (A/C) or partial call/transcript manifests (B).

| Arm | Claim observed before kill? | Kill/wait | Resume/result | Unknown cost/tokens |
| --- | --- | --- | --- | --- |
| A native | yes | SIGKILL pid recorded; wait 2 s | 80.2 s resume; 16 turns; 179,158 tokens > 150,000 cap => `budget_exceeded`; R1 evidence JSON exists, report missing | true/true; 3 partial raw files hashed |
| B Mansio | yes (at claim) | SIGKILL worker-1 process group; wait 12 s | worker-2 reclaim attempt2/fence2, call 23,988 tokens then `stale_fence` (10 s lease expired); reclaim attempt3/fence3, call 26,283 tokens then `stale_fence`; task `dead`; wall 252.4 s; all_tasks_acked=false; 2 calls/50,271 tokens/$0.345295 | true/true (killed call usage unknown); no partial call/transcript files present |
| C hybrid | **no** (fallback 60 s poll; recorded) | SIGKILL pid recorded; wait 12 s | resume 95.2 s; 157,289 tokens > 150,000 cap => `budget_exceeded`; hybrid claim R1 by alpha, validation error (recipient lead), stale fence lease expired; R1 evidence JSON exists, report missing; task still claimed | true/true; 7 partial raw files hashed |

Observed recovery lessons: native in-process teammates stop on resume and lead
must respawn; A/C cap 150k tokens was exceeded on resume; B's 10 s lease is
shorter than a model call and the worker only renews after the call, so the
reclaimed task died by stale fence rather than completing; C did not show a
claim before the 60 s fallback kill, so this run did not exercise mid-claim
kill for C. Reassignment/ownership/fence/attempt changes are recorded in the
run summaries/events. **Harness propagation note:** raw A/C recovery summaries
record top-level `budget_exceeded=false` from the initial-phase variable while
`resume_wait.budget_exceeded=true` (tokens >150,000); raw summaries are
preserved, and `results/analysis.json` plus this report annotate overall
`budget_exceeded=true` for A/C. Independent audit R1 classification: A
incomplete/budget-exceeded; B failed (task dead/no ACK); C failed/budget-exceeded.

## 4. Cap calibration and cost-enforcement asymmetry

- Preflight tiny probe consumed 8–9 turns / 73,875–85,783 tokens for one short
  task (two preflight runs recorded in branch history); the 750k-token cap is
  tight for T1..T8 across 4 contexts. A and C exceeded it; B stayed under.
  All overruns are recorded as `budget_exceeded`; no results were trimmed.
- Native A/C gateway cost (`cost-state.totalCostUSD`) is appended at CLI
  shutdown after the live snapshot; where captured it can be recorded as
  `final_metrics`, otherwise null/unknown. B print JSON reports
  `total_cost_usd` per invocation. Cost comparison is therefore tokens-only
  for A/C; B cost is reported for transparency.

## 5. Citations and provenance

- Citation audit command/output: `results/citation_audit.json`; all URLs
  fetched with `curl -L --max-time 20 -w %{http_code}`; 40-hex GitHub commit
  pins checked via commit URL HTTP status; cited source paths checked via
  `raw.githubusercontent.com/<repo>/<commit>/<path>` where derivable. The
  revised script also flags non-40-hex/invalid commit strings (previously it
  silently ignored 41/42-char placeholders and 12-char prefixes; A now shows
  7 invalid out of 15 commit strings across 12 unique repo entries, B/C 0).
  40-hex commit checks returned 200; invalid commits, source-path 404s, and
  unresolved paths are counted honestly, not silently corrected. The
  independent auditor has sampled claims and issued final classifications in
  §0.
- Sanitized transcript trees and SHA-256 manifests: `results/<arm>/`.
  Raw local archive: `/tmp/mansio-claude-native-raw/arms/<arm>/` (mode 0700).
- Recovery events: `results/<arm>/recovery_events.jsonl` for A/C;
  `results/B_recovery/events.jsonl` includes `intervention_kill`.
- No secrets/API keys were printed or committed; secret scan mode `tracked
  files`: OK. No Lambda10 load; no multi-host claim.

## 6. Audit handoff (independent audit completed)

Independent auditor inspected the raw local archive + sanitized
`results/<arm>/`, `results/analysis.json`, `results/citation_audit.json`, and
this report; audit verdict is PR #631 comment `7925693124` and full report
`research/claude_native_semantics/AUDIT.md` on PR #630 head `15712cd`.
Final classifications: A **FAILED**, B **PARTIAL**, C **FAILED**; R1 A
incomplete/budget-exceeded, B failed, C failed/budget-exceeded. Corrections
are in §0. Draft PR #631 remains unmerged; paper docs stay draft in
Oaklight/mansio-paper#17 with no manuscript claim pending merge.
