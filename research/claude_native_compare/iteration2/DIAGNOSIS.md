# Iteration 2 pre-run diagnosis (frozen from iteration 1 evidence)

Date: 2026-12-21. This diagnosis uses the committed, immutable iteration-1
results in `research/claude_native_compare/results/` (branch
`research/claude-native-three-arm`, HEAD `becca75`). No iteration-1 result is
edited or rerun on this branch.

## 1. Harness schema mismatch (frozen contract disagreement)

Evidence from iteration-1 `results/analysis.json` and the committed evidence
files:

- Two incompatible contracts existed in the same frozen harness:
  `workload.OUTPUT_SCHEMA` allowed message recipients
  `coordinator|lead|peer|alpha|beta|gamma|...`, while
  `research/background/swarm.py::validate_result` accepted only
  `coordinator`, `worker-1..3`, and `auditor`.
- This rejected otherwise well-formed outputs: A T1–T4, C T3, and A/C R1
  failed recipient validation; C T2 used an invalid wrapper (`evidence`,
  `findings` instead of `task_id`, `kind`, `project`, `summary`, ...).
- B worker prompts omitted the required `project` wrapper field and still
  invited follow-up `subtasks` although the fixed workload required
  `subtasks: []`; the validator and prompt therefore disagreed.
- Neither A nor C ran a validation gate before an agent marked a task
  complete; post-run validation was manual and inconsistent across arms.

Root causes: duplicated schema/validator definitions, no single executable
contract shared by prompts/workers/CLI/post-run checks, and no per-task
validator command available to agents.

Fix in iteration 2:
- One self-contained stdlib contract in
  `research/claude_native_compare/evidence_contract.py` defines allowed
  recipients, task metadata (project/kind), required finding/repository
  fields, full-40-char-lowercase-hex commit or exact `unverified`,
  `subtasks: []`, and synthesis report length.
- `workload.OUTPUT_SCHEMA`, native prompts, B constraints/worker validation
  (`MANSIO_EVIDENCE_CONTRACT_V2=1`), hybrid CLI publish validation, and
  post-run `postrun.validate_outputs` all use that single contract.
- The contract file is copied into each run directory as
  `validate_evidence.py`; A/C teammates and the lead, and B workers, are told
  to run it before completion/publish/synthesis.
- `run_dir/hybrid_cli.sh` wraps the hybrid CLI with the same strict contract
  and hides harness/home paths from the generated prompt.

## 2. A fabricated citations and unverified claims

Evidence from iteration-1 `results/A_native/` and its raw transcript:

- A T4 contained placeholder/non-SHA commit strings:
  `862ffdcd8720e8a3d1234567890abcdef12345678` (41 chars) for
  `temporalio/temporal`; `0045630c9d65a1b2c3d4e5a6f7a8b9c0d1e2f3a4b5`
  (42 chars) for `nats-io/nats-server`; and `verified HEAD main 2026-12-10`
  for `langchain-ai/langgraph`.
- A T5–T7 contained 12-char commit prefixes (for example
  `88bcebd3ffcc`, `d317b76f78e8`, `bdd9c9edfaeb`) copied from teammate
  summaries.
- A `report.md` stated all commits were pinned via the GitHub API and all
  code paths were curl-verified (line 53), which the evidence did not support.
- Raw transcript timestamps: the lead fallback wrote T1–T7 fallback evidence
  at `2026-12-21T19:57:38.310Z`; beta wrote T3/T4 around `19:58:08`/`19:58:27`
  but did not replace the Temporal placeholder; gamma wrote an invalid wrapper
  for T5–T7 at `19:56:51`; the lead later restored short T5–T7 details.
- Post-run citation audit: A had 7 invalid commit strings of 15 checked across
  12 unique repository entries, 1 bad URL, 12 bad paths, 6 unresolved paths;
  B had 0 invalid commits, 0 bad URLs, 12 valid commits, 5 bad paths, 6
  unresolved; C had 0 invalid commits, 0 bad URLs, 2 commits, 1 bad path.

Root causes: no validation gate on the A shared-filesystem path; lead fallback
wrote/overwrote teammate evidence files; commit strings had no format
enforcement; teammates never verified or fixed their files; the synthesis
report repeated unverified claims.

Fix in iteration 2:
- Native prompts explicitly forbid the lead from writing or overwriting T1–T7
  evidence files and from fabricating fallback evidence; teammate files are
  owned by teammates.
- The shared validator rejects short prefixes, free-text commits, non-hex or
  wrong-length placeholder shapes, missing/wrong kind, wrong project, legacy
  wrappers, unknown message recipients, and missing messages/subtasks. A
  well-shaped 40-hex commit cannot be proven real offline; post-run citation
  audit checks commit existence via HTTP.
- Every teammate must run `validate_evidence.py` before completion; the lead
  must validate all T1–T7 files before starting T8; the hybrid CLI validates
  before publish; B validates inside the worker and the post-run validator
  checks every expected task for every arm.
- `postrun_validation.json` is generated for every arm/recovery and is part of
  the published evidence. Citation audit runs with invalid-commit detection
  and HTTP commit/path checks.
- Reports must state verification status accurately; unvalidated claims are
  recorded as failures in the audit, not silently corrected.

## 3. Measurement asymmetries fixed in iteration 2

| Asymmetry | Iteration-1 behavior | Iteration-2 fix |
| --- | --- | --- |
| B model contexts | a fresh stateless `claude -p` per task (8 CLI calls/contexts) vs A/C 4 persistent contexts | one persistent `--session-id` then `--resume` session per B worker in a stable work dir; lead uses its own persistent context |
| B cost accounting | cumulative `total_cost_usd`/`modelUsage` on resume would double-count | per-call cost delta recorded as `cost_usd`; cumulative recorded separately; state file per agent; verified by probe (0.01441 -> 0.0294 cumulative, per-call usage 2717 -> 2798 input tokens) |
| B per-call caps | 18 turns/$1.20 main, 12/$0.80 recovery | per-invocation limits aligned to arm-wide totals (80/$8.00 main, 20/$2.00 recovery); watchdog still enforces arm totals across calls |
| B raw filenames | `{agent}-{task}-attempt{n}.json` overwritten on re-claim | unique suffix `{agent}-{task}-attempt{n}-{uuid8}.json` |
| Synthetic native assistant events | `<synthetic>` "No response requested." counted as a turn/model | skipped in `collect_native_metrics` and transcript model extraction; count recorded |
| Recovery budget flag | resume `budget_exceeded` not propagated to top level | propagated from watchdog and `resume_wait` into config/summary |
| C prompt SHA | sanitized prompt SHA differed from raw because of harness/home path | hybrid CLI wrapper hides harness/home paths; raw and sanitized manifests still record both hashes |
| B recovery staleness | 10 s lease expired during model calls (stale fences/dead tasks) | background heartbeat renews the claim lease while a model call is in flight; worker-1 kill still tests reclaim after lease expiry |
| B partial transcripts | path assumed non-persistent work dirs | also collects persistent worker-1 session transcript |
| B worker prompt | omitted `project`, invited subtasks | requires project and explicit `subtasks: []` |

Known residual limits disclosed before live runs: (a) well-shaped 40-hex
commit strings pass offline format validation and are verified only by the
post-run citation audit; (b) native A/C evidence files live on a shared
filesystem, so lead overwrite is forbidden by prompt and checked by transcript
audit rather than enforced by the filesystem; (c) B worker message delivery
accepts the same shared recipient allowlist but only worker/coordinator inboxes
are read by B workers.

Unavoidable structural differences remain and are reported, not hidden:
A/C use the interactive native TUI team with Agent/Task/SendMessage tools;
B uses three `claude -p` worker processes plus one lead process with only Bash
and Mansio tools. Both ask the same requested model `sonnet`; authoritative
model identity is read from transcript `message.model`. Token/turn/cost caps
are identical totals. CLI invocation counts are counted per arm and reported
with their structural meaning.
