# Mansio v1 self-organizing background-research swarm report

**Date:** 2026-12-21 (UTC)  
**Experiment branch:** `research/background-swarm` (clean worktree
`/home/pding/projects/mansio-v1-background-swarm`)  
**Host:** `pding-x1` (Linux 6.18.68-2-lts x86-64, Python 3.14.10)  
**Run code commit:** `1acfa4e312b49ddc5417456de0d06e8c13a0a6e0` (workers executed
this clean commit; recorded explicitly in `run_summary.json` `config.run_source`);
results were re-exported with source-state capture at
`e5afcac7117a059f314973284694e9a3aeb19374` (`source.dirty=false` at export);
baseline code commit `85c754ca60256708993e3b48087961c3f60937fd`. The clean-run
`config` (including `wall_s=374.726`) was restored from the pre-reexport
run_summary backup after review and export now preserves it via
`run_config.json`; the original pre-reexport source field showed execution head
`1acfa4e` with dirty=true only because that version wrote outputs before
capturing git state.  
**Raw evidence:** `research/background/results/` (`run_summary.json`,
`events.jsonl`, `raw_calls/`, `artifacts/`, `baseline_summary.json`,
`baseline_raw.json`, `citation_audit.json`, aborted-attempt archives)  
**Deliverable review:** `LITERATURE_REVIEW.md`

## 1. Result summary

- **Bounded result: supported.** Mansio v1 successfully carried one open-ended
  background literature/repository research objective through 3 real worker
  processes, autonomous decomposition, competing claims, dependency-gated
  synthesis, typed messages, and CAS evidence artifacts. All 9 mailbox tasks
  (1 objective, 7 literature deep-dive tasks, 1 synthesis) were `acked`, with
  9/9 successful model calls and 0 stale-fence or validation errors in the
  clean run.
- **Workers performed real work:** 3 OS processes (`worker-1`, `worker-2`,
  `worker-3`) ran Claude Code headless CLI (`claude -p`, version 2.1.352) with
  `--tools Bash --allowedTools Bash --permission-mode dontAsk --safe-mode
  --strict-mcp-config --model sonnet`. Bash was the only exposed tool but is
  **not an OS/filesystem sandbox** (full shell as invoking user, temp cwd);
  a container/OS sandbox is recommended for untrusted reruns. The gateway
  mapped requested alias `sonnet` to reported model **`muse-spark-open`** for
  all 9 calls; no fake worker, canned response, or model substitution is
  hidden.
- **Not a production/distributed claim:** single-host local SQLite WAL +
  LocalCas, no live crash/fault injection, no multi-host, no statistical
  performance comparison, and final review text received orchestrator/auditor
  edits after citation-path audit (see truth labels below).

## 2. True vs scripted orchestration (explicit labels)

| Component | Label | Evidence / limit |
|---|---|---|
| Initial objective publication | **Scripted by user/harness** | `coordinator` enqueues one `objective` mailbox row with the user objective and 7 coverage areas. Objective prompt is fixed in `swarm.py`; no subtask list is pre-published. |
| Objective decomposition | **Autonomous worker** | `worker-2` claimed `objective` and returned 8 subtasks (7 literature + `synthesis` with dependencies on all 7), committed atomically with ACK via `ack_with_messages`; no human subtask IDs injected. |
| Task discovery/claiming | **Autonomous competing workers** | Each separate worker process polls `board` and uses `list_messages` + dependency check + `claim_specific`; task ownership split worker-1: 4, worker-2: 3, worker-3: 2 (including objective/synthesis). |
| Research, source fetching, citations | **Autonomous workers (real model calls)** | Each worker fetched URLs/repos with Bash curl/git; all 9 raw Claude CLI JSON outputs saved under `results/raw_calls/`. Report/model metadata is gateway-reported. |
| Dependency scheduling | **Worker-declared + harness-enforced** | Dependencies come from the objective worker's JSON; harness keeps blocked synthesis `pending` until all dependency rows are `acked`; observed synthesis claimed after all 7 evidence tasks. |
| Evidence artifacts | **Mansio LocalCas** | Each task publishes a `LocalCas` artifact with producer/task/base_revision/readers; 9 artifacts exported from CAS (8 JSON + 1 markdown draft). |
| Worker-to-coordinator messages | **Worker-generated, Mansio Envelope** | 9 `message_send` events; each task sent at least one message with its artifact reference to `agents/coordinator`. Peer-message capability exists (schema and test), but live workers sent no peer replies; this is a limit, not claimed as peer dialogue. |
| Synthesis draft | **Autonomous worker** | `worker-1` claimed `synthesis` only after all 7 dependencies were acked, resolved dependency artifacts through LocalCas, and returned 27,697-char markdown draft (`results/artifacts/synthesis.md`). |
| Final `LITERATURE_REVIEW.md` and audit | **Orchestrator/auditor edited** | A separate Claude-session auditor verified URLs/commits, corrected worker path/tag errors, and assembled final review. Not purely autonomous output. |
| Fake workers / tmux dispatch | **None** | Separate OS worker processes call Claude CLI; coordination state is exclusively Mansio SQLite Mailbox/Envelope/LocalCas. No tmux or manual per-task dispatch. |

## 3. Task, agent, lease, fence, and artifact log

All claims/renewals/ACKs are in `results/events.jsonl` (77 events:
1 enqueue, 3 spawn, 3 start, 9 claim, 9 inbox_read, 9 model_call, 9 renew,
9 artifact_publish, 9 message_send, 1 task_decompose, 9 ack, 3 exit, 3 reaped).
Owner strings include agent + PID + random suffix. All tasks had fence `1`,
attempt `1`, revision `4` at ACK (enqueue rev 1 → claim rev 2 → renew rev 3 →
ACK rev 4); dependency gating prevented synthesis claim until all 7 dependency
rows were acked.

| Task ID | Kind | Claim owner (agent) | Fence | Attempt / revision | Dependencies | Artifact (LocalCas digest prefix) | Outcome |
|---|---|---:|---:|---|---|---|---|
| `objective` | objective | `worker-2-1948433-d8991630` | 1 | 1 / 4 | [] | `sha256:cb752ac3c…` JSON | acked |
| `durable-execution` | literature | `worker-2-1948433-d8991630` | 1 | 1 / 4 | [] | `sha256:c25651cdd…` JSON | acked |
| `message-brokers` | literature | `worker-1-1948432-609dad39` | 1 | 1 / 4 | [] | `sha256:6097280f5…` JSON | acked |
| `distributed-actors` | literature | `worker-3-1948434-2a2e0238` | 1 | 1 / 4 | [] | `sha256:0b29874d2…` JSON | acked |
| `multi-agent-frameworks` | literature | `worker-1-1948432-609dad39` | 1 | 1 / 4 | [] | `sha256:30dca247e…` JSON | acked |
| `swarm-comparators` | literature | `worker-2-1948433-d8991630` | 1 | 1 / 4 | [] | `sha256:b2961bd1f…` JSON | acked |
| `agent-protocols` | literature | `worker-3-1948434-2a2e0238` | 1 | 1 / 4 | [] | `sha256:04cc1d25a…` JSON | acked |
| `durability-primitives` | literature | `worker-1-1948432-609dad39` | 1 | 1 / 4 | [] | `sha256:e1c906cc0…` JSON | acked |
| `synthesis` | synthesis | `worker-1-1948432-609dad39` | 1 | 1 / 4 | `durable-execution`, `message-brokers`, `distributed-actors`, `multi-agent-frameworks`, `swarm-comparators`, `agent-protocols`, `durability-primitives` | `sha256:2eea1bd95…` markdown | acked |

- **Lease/renew/fence:** configured lease 600,000 ms; each claim recorded
  `lease_until_ms`; each task called `renew` before publishing/ACK, incrementing
  revision and logging the new lease. Zero `stale_fence` events in the clean run.
- **Atomic successor/communication:** objective ACK used `ack_with_messages` to
  insert 8 subtask rows atomically; every task ACK inserted its coordinator
  message + optional subtasks; `message_send` events include artifact digest.
- **Dependencies:** synthesis row remained `pending`/blocked during the 7
  literature tasks; all 7 were acked before `worker-1` claimed synthesis.
- **Model/cost accounting:** 9 calls, 352,116 gateway-reported tokens,
  `$2.4325` gateway-reported cost, 374.7 s wall (run config `wall_s`).
  Per-call wall 47.9–111.5 s; total turns 54.
- **Commands:** see `research/background/README.md` (reproduce section);
  exact per-worker spawn commands are in `events.jsonl` (`worker_spawn`).

## 4. Manual single-agent baseline (bounded feasibility comparison)

One direct Claude Code CLI invocation received the same objective without
Mansio mailbox/decomposition/artifacts (`research/background/baseline.py`,
commit `85c754c`). It returned valid JSON in 4 turns.

| Metric | Mansio swarm (3 workers) | Manual single-agent baseline |
|---|---:|---:|
| Worker processes / model calls | 3 / 9 | 1 / 1 |
| Model turns total | 54 | 4 |
| Gateway tokens | 352,116 | 26,709 |
| Gateway cost (USD) | 2.4325 | 0.237345 |
| Wall time | 374.7 s | 258.3 s |
| Reported model | `muse-spark-open` | `muse-spark-open` |
| Findings returned | 27 unique evidence URLs (worker artifacts) | 8 |
| Synthesis/report size | 27,697-char worker draft; audited final review | 5,985 chars |
| Durable tasks / artifacts | 9 mailbox tasks, 9 CAS artifacts | 0 / 0 |
| Failure/validation status | 0 model errors, 0 validation errors | success; several baseline repo/tag references are stale or misdirected (e.g. `google-a2a/A2A`, MCP `specification` path, temporal tag) |

**Interpretation:** n=1, different scope and no controlled quality judge; this
is feasibility evidence, not a performance claim. The swarm spent ~10× cost
and ~4.5× tokens for deeper repository coverage, coordination/artifact
provenance, and auditable structure; the manual baseline was much cheaper but
shallower and included unverified/stale repo references. The swarm's final
review also required post-run human/auditor corrections, so autonomous quality
is not claimed to exceed the baseline without a controlled rubric.

## 5. Failures, fixes, and archived aborted attempts

1. **Aborted attempt 1 — Bash permission denied** (`results/aborted_attempt_permission_denied/`):
   initial `--allowedTools "Bash(curl:*),Bash(git:*)"` denied multi-command
   pipelines at `dontAsk`; objective decomposition succeeded but literature
   workers returned empty findings. Aborted, harness changed to
   `--allowedTools Bash` (with `--tools Bash` only), commit `409c4b0`.
2. **Aborted attempt 2 — validation rule too strict** (`results/aborted_attempt_validation_rule/`):
   validator required `github.com` in `finding.url` but rejected
   `raw.githubusercontent.com`; workers produced valid evidence but two tasks
   acked `error`. Aborted, validation broadened to GitHub hosts, commit
   `1acfa4e`; fresh run archived.
3. **Clean successful run** at `1acfa4e`, 9/9 acked, 0 validation/stale-fence
   errors; preserved under `results/` (export source field fixed in `e5afcac`
   to capture git state before writing outputs).
4. **Baseline prompt fix:** `BASELINE_PROMPT.format` initially raised
   `KeyError` on literal JSON braces; escaped braces in commit `85c754c`;
   baseline then succeeded.
5. **Audit corrections:** worker artifacts contained wrong Temporal/CrewAI paths
   and HEAD-vs-tag conflations; auditor verified URLs (27/27 HTTP 200), pinned
   commits/tags, corrected paths in final `LITERATURE_REVIEW.md`, and recorded
   details in `results/citation_audit.json`. GitHub API unauthenticated rate
   limit was reached during audit; later checks used raw URLs/`git ls-remote`.
6. **Post-review harness fixes (after independent review at `8018f70`):**
   preserved `config` on re-export (`run_config.json` + existing summary
   fallback; restored current clean-run config) and recorded
   `config.run_source`; validated follow-up subtask ids/schema for literature
   tasks; sanitized export artifact filenames; guarded `--run-dir` against
   root/home/repo/symlink/unmarked deletion; qualified README/report Bash and
   event-field wording. Live model outputs/artifacts were not re-run or
   changed; reviewer-identified code fixes apply to harness and future runs.

## 6. RQ3 assessment (Mansio as durable L3 coordination substrate)

**What the evidence supports (bounded):**

- A single open-ended objective can be durably published and autonomously
  decomposed into dependent tasks by a worker using real Mansio mailbox/typed
  envelope primitives.
- Multiple separate worker processes can compete for claims with lease/fence/
  revision semantics, renew before commit, and atomically ACK while enqueueing
  successors/messages (`ack_with_messages`); no duplicate ACK or stale result
  occurred in this run.
- Dependencies declared by a worker can gate claiming in the harness using
  `list_messages` + `claim_specific`; synthesis correctly waited for all
  evidence tasks.
- Evidence handoff through `LocalCas` with explicit readers/digests and
  `Envelope.artifact` worked end-to-end; messages carried evidence references
  to the coordinator.

**Gaps / required work before stronger RQ3 claims:**

- Dependency DAG gating and next-claim selection are implemented in the
  `research/background` worker harness, not as a first-class Mansio core API.
  Mansio v1 has no built-in "claim next ready task" operation; callers inspect
  `list_messages`/ACK status themselves.
- No live crash/fault injection (SIGKILL after claim/before ACK, lease expiry
  takeover, split-brain) was exercised in this run; deterministic tests cover
  atomic successor/ACK semantics but not live crash recovery.
- Worker-to-worker interactive exchange was not demonstrated: all 9 live
  messages went to `coordinator`; peer inbox send capability exists but no
  agent replied/read a peer message and changed its work.
- Long model calls have no background lease heartbeat: the harness used a
  600 s lease and 300 s call timeout and renewed only after the model call.
  A provider stall beyond the lease would require a takeover path; the live run
  did not test that boundary.
- Dynamic subagent spawning beyond the 3 pre-spawned worker processes is not
  provided by Mansio; the objective worker decomposed work but could not spawn
  new OS agents itself.
- No multi-host/distributed SQLite claim; all coordination, artifacts, and
  events are local. Final review is not purely autonomous (auditor edits).

## 7. Reproduction and provenance checks

```bash
cd /home/pding/projects/mansio-v1-background-swarm
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. python3 -m pytest \
  research/background/tests/test_background_swarm.py -o addopts='' -q
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. python3 scripts/verify_research_artifacts.py
PYTHONDONTWRITEBYTECODE=1 python3 scripts/scan_secrets.py --deny-env ROSETTA_API_KEY
```
