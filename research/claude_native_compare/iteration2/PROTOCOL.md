# Preregistered protocol v3 — RQ3 A/B/C comparison, iteration 2

Status: frozen before preflight and live runs on branch
`research/claude-native-three-arm-v2`. Previous iteration (v2 protocol) results
are immutable. This iteration repeats the same research question with the
harness defects diagnosed in `DIAGNOSIS.md` fixed.

## Research question

RQ3: For a matched open-ended multi-project GitHub literature/architecture
review task, compare coordination durability, correctness, intervention,
recovery, provenance, latency/tokens/cost across:

- **Arm A (A_native)**: Claude Code native Agent Teams, Task tools, and
  SendMessage only (interactive TUI team in tmux, 1 lead + 3 named teammates).
- **Arm B (B_mansio)**: Mansio v1 SQLite WAL Mailbox (leases, fences,
  revisions, ACK, dependency gating) + LocalCas artifacts (3 `claude -p`
  worker sessions + 1 lead synthesis session).
- **Arm C (C_hybrid)**: one native team (native intra-team messages/tasks)
  plus Mansio durable cross-project state via `hybrid_cli.sh`.
- **R1 recovery probe** per arm: bounded single-task probe interrupted with
  SIGKILL after a claim is observed, then resumed/reassigned within 300 s.

No claim of Mansio superiority is presumed; negative results are retained.

## Fixed matched workload (unchanged)

`research/claude_native_compare/workload.py`: T1–T4 (P1 infrastructure:
Temporal/Cadence, NATS/RabbitMQ, Ray/Akka, durability/fencing primitives);
T5–T7 (P2 agent coordination: AutoGen/LangGraph, minimalist swarms/OpenAI
Swarm/crewAI, MCP/A2A); T8 synthesis (BOTH, depends on T1–T7). R1 verifies
openai/swarm availability/commit.

## Matched model, tools, context, budgets

- Requested model `sonnet` for every model context; authoritative identity is
  per-response transcript `message.model` (banner/modelUsage may differ and is
  recorded separately). Preflight must show print, interactive, and persistent
  `claude -p --resume` worker `message.model` equality.
- Context: `--safe-mode --strict-mcp-config`; no CLAUDE.md/skills/MCP. Research
  tool is Bash (curl/git); A/C also have native Agent/Task/SendMessage tools.
- Main caps (all arms, totals): wall <= 900 s, <= 80 API turns, <= 750,000
  tokens (input+output+cache creation+cache read), <= $8.00 gateway-reported
  cost, <= 12 CLI invocations, <= 3 concurrent research workers. B per-call
  CLI limits are set to the same totals (80 turns/$8.00); the watchdog enforces
  arm totals across calls.
- Recovery caps (all arms, totals): wall <= 300 s, <= 20 API turns, <= 150,000
  tokens, <= $2.00, <= 4 CLI invocations, 1 research worker + 1 lead context.
- B uses persistent per-worker model sessions (`--session-id` then
  `--resume`) with per-call cost delta accounting; A/C use persistent native
  session contexts. Unavoidable CLI/UI structural differences are reported.
- Synthetic `<synthetic>` assistant events are excluded from turns/models/tokens.

## Single evidence contract and validation gate

`research/claude_native_compare/evidence_contract.py` is the only contract.
It requires task_id/kind/project/summary wrappers, at least one finding with
URL/claim/relevance/date, at least one repository with repo/url/ref/source_paths
and all nine comparison fields plus gaps, a full 40-char lowercase hex commit
or exact `unverified`, notes_markdown, allowed message recipients, and
`subtasks: []`, and exact wrapper `kind`/project match. Synthesis requires
task_id T8_synthesis, kind synthesis, project BOTH, summary, report_markdown
>= 200 chars, allowed messages and subtasks: []. `postrun.py` requires each
literature/R1 task to have its own validated evidence JSON (from
`evidence/<task>.json` or `artifacts/<task>.json`); `report.md` never
substitutes for literature evidence. Offline commit validation checks
40-char lowercase hex shape only; the citation audit checks existence over
HTTP. Native A/C evidence files share a filesystem; lead overwrite is
prompt-forbidden and transcript-audited, not filesystem-enforced. Every run
directory gets `validate_evidence.py`; A/C teammates
must validate before completing, the lead must validate T1–T7 before T8; B
workers validate with `MANSIO_EVIDENCE_CONTRACT_V2=1`; C validates on publish;
post-run validation is run for all arms and recovery and saved as
`postrun_validation.json`.

## Predeclared outcomes and success rubric

Primary outcomes:
1. Evidence task validity count (post-run contract validation) and wrapper
   correctness.
2. Synthesis report completeness: comparison matrix (8 systems), citation
   table (URL/commit/date/claim), Mansio design lessons, Related Work notes,
   gaps/limits.
3. Citation integrity: HTTP status for cited URLs, commit existence/format,
   source path checks; fabricated/unverified claims flagged.
4. Multi-project overlap (P1 and P2 progress), dependency gating, ownership/
   reassignment evidence, message/ACK counts.
5. Recovery after SIGKILL: reclaim/reassignment, stale-fence/duplicate-ACK
   absence, task completion.
6. Provenance: raw transcripts/artifacts preserved locally mode 0700;
   sanitized copies committed with original/sanitized SHA-256; raw and
   sanitized prompt hashes recorded; unknown recovery cost/tokens annotated,
   never treated as zero.
7. Cost/latency: wall seconds, API turns, tokens, gateway cost delta/total.

Success classification (same for each arm):
- **full**: T1–T7 evidence valid, T8 report has all five elements, zero
  fabricated citations in delivered report.
- **partial**: at least T1–T7 complete/valid or report missing 1–2 elements,
  or minor unresolved citations.
- **failed**: fewer than 7 evidence tasks valid, or no report, or fabricated
  citations in the delivered report.

A failed or stalled preflight is not a success and blocks live runs. Invalid
or unvalidated outputs are failures regardless of prose claims.

## Procedure (frozen)

1. Commit protocol, diagnosis, harness, tests, and config on branch
   `research/claude-native-three-arm-v2` (no force push).
2. Run preflight on the exact committed clean HEAD into
   `research/claude_native_compare/results_iteration2/preflight`: print probe,
   interactive team probe (lead + alpha Bash, no trust dialog), persistent B
   worker session probe, model equality, permission gate, clean-tree gate, and
   sanitized metadata/raw archive.
3. Commit preflight results. Request independent peer protocol/code re-audit;
   proceed to live runs only after PASS.
4. Run A/B/C main and A/B/C recovery once on the frozen HEAD with matched caps;
   archive raw outputs under mode-0700 local storage
   `/tmp/mansio-claude-native-raw/iteration2/`; sanitize into
   `research/claude_native_compare/results_iteration2/`.
5. Run deterministic citation audit with invalid-commit detection, post-run
   validation review, and independent live audit.
6. Publish iteration-2 report/analysis and append canonical docs/paper notes;
   never modify iteration-1 results. Record any post-run corrections with
   commit and rationale.

## Immutability and constraints

- Iteration-1 branch/results/PR remain unchanged.
- No secrets/API keys in commands, logs, results, or commits; sanitize home
  paths, sockets, emails, secret patterns, unrelated local session lists.
- No force push; keep worktree clean at completion; do not touch shared dirty
  paper tree or other agents' worktrees.
- No Lambda10 model loads or multi-host claims.
