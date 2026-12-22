# Mansio-backed bounded literature swarm — live model run report

> **Terminology (updated after independent review):** the live model workflow
> uses real 3-process Mansio self-claim, lease/fence/ACK coordination and
> **bounded model-authored decomposition**. The harness prescribes the
> 4-literature + 1-synthesis topology and synthesis dependencies; the worker
> model authors the repositories, task IDs, titles, prompts, and messages.
> It is not unconstrained open-ended decomposition.

**Date:** 2026-12-21
**Branch / PR:** `research/background-swarm-adapter` (draft PR #628)
**Initial live run source:** `affaec4777f9d965dec2216089cb98552a60bf09`
(clean tree at start and end; `results/model_live/summary.json`).
**Latest clean labeled run source:** `d7c84e4231382eb5311d40037c48c5fb0e4e2bba`
(clean tree at start and end; `results/model_live_labeled/summary.json`).
**Latest live model-worker SIGKILL recovery source:** same `d7c84e4`
(clean tree at start and end; `results/model_recovery_live/summary.json`).
**Live output archive:** `results/model_live/` in this branch; raw local run at
`/tmp/mansio-bg-swarm-adapter-live-20261221/`.
**Static orchestration control:** `results/static_control/` (deterministic
handler; not a model baseline).
**Objective:** `MODEL_OBJECTIVE.md` (SHA-256 recorded in
`results/model_live/run_config.json`); host `pding-x1`; single host; no
Lambda10 load; no API keys recorded.

## 1. Result summary

- **Bounded live result: supported.** The Mansio-backed adapter coordinated
  **3 real separate OS model-worker processes** (`agent-1` pid 2408648,
  `agent-2` pid 2408649, `agent-3` pid 2408650) over a shared SQLite WAL
  mailbox and LocalCas.  All three processes claimed work and performed real
  Claude Code CLI model calls: `agent-1` 1 task, `agent-2` 1 task, `agent-3`
  4 tasks (objective, temporal, hatchet, synthesis).
- **Bounded model-authored decomposition and self-claim:** the controller
  enqueued **only** one `objective` task
  (`controller_enqueued_task_ids == ["objective"]`); the worker claiming it
  authored the repositories, task IDs, titles, and prompts within the
  harness-prescribed 4-literature + 1-synthesis topology
  (`task_decompose_count == 1`; `agent_created_task_ids` = 5 tasks) through
  `ack_with_messages`.  No subtask IDs or repository choices were
  pre-published by the controller; topology/count are bounded by the harness.
- **Dependency-gated aggregation:** synthesis was claimed only after all 4
  literature dependencies were ACKed (claim event index 42 > last dependency
  ACK index 39), resolved dependency artifacts via LocalCas, and emitted a
  16,647-character (16,687 UTF-8 byte) markdown synthesis report.
- **Events/leases/fences/ACK:** 49 JSONL events; 1 enqueue, 6 claims, 6 `model_call`, 6 renews, 6
  artifact publishes, 6 ACKs, 17 `message_send` events (5 subtask enqueues,
  6 worker messages, 6 reports), 1 `task_decompose`; zero
  `error`/`stale_fence` events; every event has all required `EVENT_FIELDS`.
  Each task used deterministic message ID, owner with PID, fence `1`,
  attempt `1`, and per-task mailbox revision sequence 1 (enqueue) -> 2
  (claim) -> 3 (renew) -> 4 (ACK), with `lease_until_ms` (600,000 ms lease;
  renew extends it).  The controller's initial enqueue event carries
  `fence=0`/`attempt=0`; subtask `message_send` events carry the parent's
  revision 4.  The per-task mailbox DB rows hold the sequence above.
- **Model usage/cost:** 6 real `claude -p` calls, 26 total turns, 160,930
  tokens, gateway-reported cost `$1.12357`, 201.25 s wall (first enqueue to
  final report enqueue).  Requested model alias `sonnet`; gateway-reported
  model `muse-spark-open` (`[claude-code:unrecognized_model]` stderr warning
  recorded in raw calls; no permission denials).
- **No peer-to-peer dialogue claim:** live worker messages were routed to the
  collector (the model's intended recipient is stored in message payload);
  peer inbox capability exists, but this run exercised worker->collector
  messages and dependency-artifact aggregation, not interactive peer replies.

## 2. True vs scripted / orchestration labels

| Component | Label | Evidence |
|---|---|---|
| Initial objective publication | **Scripted by controller harness** | one `enqueue` event for `objective` to `board` |
| Objective decomposition | **Bounded model-authored (harness-prescribed 4+1 topology)** | `task_decompose` event from `agent-3`; harness fixes 4 literature + 1 synthesis; model chooses repositories, task IDs, titles, prompts |
| Task discovery and self-claim | **Autonomous competing workers** | all 3 OS worker processes poll `board`, use `list_messages` + dependency check + `claim_specific`; task distribution 1/1/4 |
| Research and citations | **Real model workers via `claude -p`** | 6 raw call files under `run/calls/`; raw stdout JSON, usage, cost, stderr preserved |
| Messages / artifacts | **Mansio Envelope + LocalCas** | `message_send` 17; `artifact_publish` 6 with SHA-256 digests matching exported artifacts |
| Dependency scheduling | **Worker-declared + adapter-enforced** | synthesis pending until all 4 literatures ACKed; claim index 42 after ACK 39 |
| Synthesis/aggregation | **Autonomous worker model over ACKed artifacts** | synthesis call raw output and 16,647-char (16,687 UTF-8 byte) LocalCas artifact; `report.md` hash matches artifact digest |
| Static orchestration | **Separate deterministic control only** | `results/static_control/`: controller predeclares `leaf-0`, `leaf-1`, `synth-0`; `task_decompose_count == 0`, `agent_created_task_ids == []`; not a model comparison |
| Final report prose | **Worker model output, not edited** | `report.md` is the synthesis artifact; claims/citations audited below as worker output |

## 3. Task / agent / lease / fence / ACK log

| Task ID | Kind | Claiming agent | Message/event ID prefix | Fence / attempt / rev | Dependencies | Artifact digest (prefix) | Status |
|---|---|---|---|---|---:|---|---|
| `objective` | objective/decomposition | agent-3 | `task-59b6c229...` | 1 / 1 / 4 | [] | `sha256:2c554db5...` | acked |
| `temporal-durable-execution` | literature | agent-3 | `task-5ae17be5...` | 1 / 1 / 4 | [] | `sha256:6a4b6445...` | acked |
| `dbos-transact-workflows` | literature | agent-2 | `task-f08a3356...` | 1 / 1 / 4 | [] | `sha256:57601b16...` | acked |
| `orleans-virtual-actors` | literature | agent-1 | `task-1506f19d...` | 1 / 1 / 4 | [] | `sha256:51ea8ad1...` | acked |
| `hatchet-autogen-queues` | literature | agent-3 | `task-865f74e5...` | 1 / 1 / 4 | [] | `sha256:9d8f1300...` | acked |
| `synthesis` | synthesis | agent-3 | `task-7250585c...` | 1 / 1 / 4 | all 4 literature IDs | `sha256:f0d76e3a...` | acked |

All tasks have one claim, one renew, one artifact publication, one ACK, and
one report message; no duplicate claims/ACKs, stale fences, or validation
errors.  Model-chosen decomposition: temporalio/temporal, DBOS Transact
Python, dotnet/orleans, and Hatchet + AutoGen (5 repositories across 4
deep-dives).

## 4. Static orchestration distinction

- **Live self-organizing model run:** controller published only `objective`;
  `task_decompose_count == 1`; `agent_created_task_ids` contains 5 worker-made
  tasks; 3 real model worker processes each executed model calls.  The
  decomposition is bounded model-authored (harness-prescribed 4+1 topology;
  model authors repositories, task IDs, titles, prompts).
- **Separate deterministic static control** (`results/static_control/`):
  `run-bounded --mode static` published the complete fixed plan
  `leaf-0`, `leaf-1`, `synth-0`; `task_decompose_count == 0`;
  `agent_created_task_ids == []`; 3 worker processes claimed/ACKed fixed work
  with deterministic `StaticHandler` (no model calls).  This control is
  synthetic/deterministic and is **not** a matched model static baseline; it
  verifies that the adapter reports static orchestration differently from
  worker-created decomposition.

## 5. Citation audit of worker artifacts/report

- Recursive URLs in artifacts + `report.md`: **21 unique URLs, 21 HTTP 200**
  (`curl -L`).
- Repository commit pins: **5 full 40-hex main commits, 5 HTTP 200**.
  Tag labels in the report (Temporal v1.33.0, Hatchet v0.123.4, Orleans
  v10.4.2, DBOS 3.9.0, AutoGen python-v0.7.5) are real tags but their tag commits differ from the
  pinned main HEADs (e.g., Temporal tag commit `27a8c6b8...` vs main
  `8e93fea...`); the report table does not list separate tag SHAs, so treat
  tag labels as version context, not pinned tag commits.
- Source paths: **16/22 returned 200** at the stated main commits; 4 are
  directories (raw URL 404, unresolved as file paths): Hatchet
  `pkg/scheduling/v1/`, AutoGen `.../autogen_agentchat/teams/`, Orleans
  `src/Orleans.Runtime/Catalog/`, `src/Orleans.Runtime/GrainDirectory/`.
  **2 file paths returned 404**: Temporal `service/history/historyEngine.go`
  and AutoGen `.../conditions/HandoffTermination` (the directory contains
  `_terminations.py`, not that path).  These are path-precision errors, not
  fabricated full commit hashes; no placeholder commit strings were found.
- Claim quality: worker evidence URLs/commits are real and reachable; the
  synthesis report makes architectural/gap claims derived from worker
  evidence, and its “Mansio advantage” comparisons are model-authored bounded
  observations, not independently benchmarked or multi-host claims.  This
  run is a coordination feasibility experiment, not a literature-quality
  benchmark.

## 6. Verification / audit performed

Commands and results:

```text
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. python -m pytest \
  research/background_swarm/tests -o addopts='' -q
# 7 passed (shared-board static self-claim, fake-CLI model experiment,
#           dependency gating, model usage, CLI, crash/restart, static/self bounded)

ruff check research/background_swarm
# All checks passed!

PYTHONPATH=src:. python scripts/scan_secrets.py --deny-env ROSETTA_API_KEY
# secret scan OK

PYTHONPATH=src:. python scripts/verify_research_artifacts.py
# artifact verification OK (manifests including this results SHA256SUMS)
```

Additional independent checks on `results/model_live/`: summary `ok=true`;
3 distinct worker PIDs equal spawned PIDs; 3/3 workers have >=1 model call;
controller enqueued only `objective`; `task_decompose_count=1`; 5
agent-created tasks; dependency gating true; 6 ACKs all fence=1/attempt=1/rev=4;
0 error/stale events; all `EVENT_FIELDS` present; event, artifact, and report
SHA-256 values match; raw calls sum to event tokens/cost; no `/home` path
leaks; no secrets; static control `ok=true`, `task_decompose_count=0`.

## 7. Reproduce

```bash
# all commands from a clean checkout of this branch
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. python -m pytest \
  research/background_swarm/tests -o addopts='' -q

PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. python -m research.background_swarm.model_experiment \
  --outdir /tmp/mansio-bg-swarm-adapter-live-repro \
  --objective-file research/background_swarm/MODEL_OBJECTIVE.md \
  --agents 3 --timeout 900 --lease-ms 600000 --model sonnet \
  --model-max-turns 18 --max-budget-usd 1.2 --call-timeout-s 300 \
  --parse-retries 2

PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. python -m research.background_swarm.cli \
  run-bounded --outdir /tmp/mansio-bg-swarm-adapter-static-repro \
  --mode static --agents 3 --timeout 30 --lease-ms 10000
```

## 8. Limits

- Single host, local SQLite WAL + LocalCas; no network filesystem, multi-host,
  distributed consensus, failover, or partition claims.
- n=1 bounded open-ended run; model behavior nondeterministic; no performance
  or literature-quality comparison claim; no Lambda10 load.
- Workers use real Claude Code CLI from a temp working directory with Bash
  tool (not an OS sandbox); prompt/output raw files contain no API keys, but
  Bash runs with invoking-user permissions.
- Live worker messages went to the collector, not peer-to-peer replies;
  messages, artifacts, and synthesis remain inspectable in raw events/CAS.
- The initial/replication main live runs had no crash/fault injection;
  deterministic scripted SIGKILL evidence is in Section 11 and a real
  model-worker SIGKILL/reclaim run is in Section 15.
- Independent peer audit of the initial live model run completed on 2026-12-21
  (verdict: PASS, no blockers; see Section 9).  A later independent review at
  `a979b35` raised method/adapter blockers that were addressed in `d7c84e4`
  and the new clean labeled run/recovery evidence in Sections 14–15.


## 9. Independent audit (read-only, 2026-12-21)

A separate read-only audit was run against commit `0dcb37e` and the raw
original run directory.  Scope: code path from controller to 3 OS worker
processes to `claude -p`; 6 raw call files against events/artifacts/summary;
dynamic decomposition and shared-board `claim_specific`; dependency gating;
event fields, deterministic IDs, leases, fences, revisions, ACKs, hashes;
static control; live URL/commit/path checks; and hygiene (tests, ruff, secret
scan, artifact verifier, path leak scan).

Verdict: **PASS — no audit blockers.**  Findings recorded by the audit:

- Three distinct worker PIDs match across summary, worker logs, and event
  `pid`/`owner` fields; each worker has at least one of the 6 model calls;
  raw call output, usage, cost, prompt hashes, and artifacts are consistent;
  no canned/fallback production path.
- Controller enqueued only `objective`; the model created 5 subtasks and the
  synthesis dependencies; synthesis claim event index 42 follows the last
  dependency ACK index 39; the synthesis prompt contains all 4 dependency
  artifacts.
- All 49 events carry required fields; zero error/stale-fence events; no
  duplicate claim/ACK; per-task mailbox revisions are 1->2->3->4 with fence 1
  and attempt 1; deterministic IDs and LocalCas/report hashes match.
- The deterministic static control is labeled correctly and is not a matched
  model baseline.
- Live citation audit: 21/21 URLs and 5/5 full main commit pins returned HTTP
  200; 16/22 source paths returned 200, 4 are directory raw-URL 404s, and 2
  file paths 404 (disclosed in Section 5); tag labels are real tags whose
  commits differ from the main pins (disclosed in Section 5).
- Minor text discrepancies found by the audit were corrected in this report:
  synthesis report length (16,647 characters / 16,687 UTF-8 bytes), complete
  49-event breakdown including `model_call`, precise fence/revision wording,
  and adding AutoGen `python-v0.7.5` to the tag disclosure.

Audit limits: process/PID/model-call evidence is internally consistent
single-host run evidence without external OS-level attestation; the live run
has no crash/fault injection and no peer-to-peer dialogue (messages route to
the collector); n=1.  The raw worker-authored `report.md` is unedited model
prose and overstates path verification; Section 5 is the authoritative
citation audit.


## 10. Fresh live replication run (2026-12-21b)

A second bounded live run was executed on branch head `a979b35` (clean
`source_at_start`) with the same declared objective, 3 real `claude -p` worker
processes, lease 600,000 ms, model alias `sonnet`, 18 model turns/call, $1.2
budget, 300 s call timeout.  Raw results are committed under
`results/model_live_rerun/`.

- **Result:** `ok=true`, `quiescent=true`, no failure; 49 events; 6 claims,
  6 `model_call`, 6 renews, 6 artifact publishes, 6 ACKs, 17 `message_send`
  (5 subtask enqueues, 6 messages, 6 reports), 1 controller enqueue, 1
  `task_decompose`; 0 error / stale-fence events; all required `EVENT_FIELDS`
  present.
- **Processes/workers:** controller pid `2549297`; 3 distinct spawned worker
  PIDs `2549301` (agent-1), `2549302` (agent-2), `2549303` (agent-3), all
  returncode 0 and all matching event `pid`/`owner` fields.  Model calls:
  agent-1 = 4, agent-2 = 1, agent-3 = 1; ACKed tasks: agent-1 = 4, agent-2 =
  1, agent-3 = 1 (distribution differs from the first run's 1/1/4).
- **Autonomous choice:** controller enqueued only `objective`; the model
  selected 4 repositories/tasks different from the first run:
  `temporal-durable-execution`, `nats-jetstream-durable-streams`,
  `orleans-virtual-actors`, `langgraph-agent-workflows`, plus dependency-gated
  `synthesis`.  `agent_created_task_ids` has all 5 worker-created IDs.
- **Dependency gating:** synthesis claim event index 42 follows the last
  dependency ACK event index 39; synthesis prompt consumed all four ACKed
  LocalCas artifacts.  Synthesis report/artifact is 17,800 characters (17,853
  UTF-8 bytes); `report.md` equals `artifacts/synthesis.md`.
- **Usage/cost:** 6 real model calls, 153,735 tokens, `$1.076575` raw/event
  total, 477.741 s wall (first enqueue to final ACK; one objective model call
  took 188.8 s).  Requested `sonnet`; reported model `muse-spark-open`; raw
  calls returncode 0, no timeouts/errors.
- **Provenance caveat:** `source_at_start` was clean at `a979b35`;
  `source_at_end` records dirty because two unrelated working-tree changes
  (`sigkill_resume_experiment.py`, an added test) were created concurrently
  while the run executed.  The model run's imported adapter/model-handler code
  was not modified.

### Full task / claim / lease / fence / ACK table (replication run)

Every row is from `results/model_live_rerun/run/events.jsonl`; all tasks
have fence 1, attempt 1, and per-task revision sequence 1 (enqueue) -> 2
(claim) -> 3 (renew/artifact publish) -> 4 (ACK), with 600,000 ms lease.
The initial controller enqueue has `fence=0`, `attempt=0`; subtask
`message_send` events carry parent revision 4.

| Task | Task/message ID | Worker owner (agent:pid:owner) | Claim rev / lease_until_ms | Renew rev / lease_until_ms | ACK rev / fence / attempt | Artifact digest | Dependencies |
|---|---|---|---|---|---|---|---|
| `objective` | `task-59b6c229c18f25af6d449f5d` | `agent-1:2549301:e85f8596` | rev 2, lease `1797892399386` | rev 3, `1797892588179` | rev 4 / 1 / 1 | `sha256:c282f5cf9286429718992c10e152d44acd9747c0aa3d763ee55565ec0b7f34a0` | `[]` |
| `temporal-durable-execution` | `task-5ae17be561f81d0dca2a83bb` | `agent-1:2549301:e85f8596` | rev 2, lease `1797892588199` | rev 3, `1797892689852` | rev 4 / 1 / 1 | `sha256:d4064551f164c869361351488f367d8329f4ee9c2d5842333f3a251de266d3a8` | `[]` |
| `nats-jetstream-durable-streams` | `task-b3699d1220333248a5ac549b` | `agent-3:2549303:e46cf783` | rev 2, lease `1797892588202` | rev 3, `1797892689884` | rev 4 / 1 / 1 | `sha256:93e4dafd644ce8fe03d20676cc4ab18ddda56b1d5d3f5a24e3a0dd977fbd5155` | `[]` |
| `orleans-virtual-actors` | `task-1506f19d39cd537535f1a112` | `agent-2:2549302:6514859c` | rev 2, lease `1797892588282` | rev 3, `1797892690827` | rev 4 / 1 / 1 | `sha256:e5bb220f4bd5672c94c46bf694795b46a8adaa073bdc2c1c0f5c0af5e62468ed` | `[]` |
| `langgraph-agent-workflows` | `task-e2168ee850caace8a618a81e` | `agent-1:2549301:e85f8596` | rev 2, lease `1797892689857` | rev 3, `1797892769447` | rev 4 / 1 / 1 | `sha256:b2c9986567935d72ba09427daf30af3d76217485469a2cb92ae7a0e60e7cd3ff` | `[]` |
| `synthesis` | `task-7250585c7737c2a8526d17be` | `agent-1:2549301:e85f8596` | rev 2, lease `1797892769454` | rev 3, `1797892877057` | rev 4 / 1 / 1 | `sha256:4abaae185757ca7f72ea42a5ee893f93eb52a4865d4c121d5fd30ea76232072b` | 4 literature IDs |

Task-decomposition event: `task_decompose` on `task-59b6c229c18f25af6d449f5d`
by agent-1 emitted the 5 subtask IDs and synthesis dependencies.  All
17 `message_send` events and deterministic message IDs (`task-*`,
`message-*`, `report-*`) are preserved verbatim in `events.jsonl`.

## 11. SIGKILL lease-reclaim test (scripted, not a model run)

A separate bounded deterministic crash/restart experiment is implemented in
`sigkill_resume_experiment.py` and committed under `results/sigkill_resume/`.
It uses a deterministic scripted handler (no model calls), spawns a real OS
worker process, SIGKILLs it while it holds an un-ACKed claim, waits for lease
expiry, and spawns a fresh OS process that reclaims and ACKs attempt 2.

- Result `ok=true`; 8 events; 0 errors; all `EVENT_FIELDS` present.
- Enqueue: `task-ff6e57ce4802a669962d9894` (revision 1).
- Attempt 1 claim: pid `2551547`, owner `agent-1:2551547:cb56b8ef`, fence 1,
  attempt 1, revision 2, `lease_until_ms=1797891824354`; harness sends
  SIGKILL (`returncode=-9`).
- Expired-lease recovery: fresh pid `2551698` (owner
  `agent-1:2551698:7089783b`) emits `release` `outcome=expired_recovered`,
  `requeued=1`, then claim attempt 2, fence 2, revision 4,
  `lease_until_ms=1797891826263`.
- Attempt 2 renew revision 5; artifact publish digest
  `sha256:fd3b08134b869fc68415e4cab30af16c60900b66b48136494c34d21c9fccc3f4`;
  ACK revision 6, fence 2, attempt 2; report message
  `report-a2c9b6632b834ec8bb7f5395`; collection `ok=true`,
  `report_text="recovered-after-sigkill"`.
- Events SHA-256: `708110df22cf53d6ee563b3c83a61f7ebc8aeb02968bc893086986ba41cd41b9`.
- Label: **scripted deterministic handler + harness SIGKILL**, not a real
  model worker crash; the live model runs above had no fault injection.  The
  existing pytest crash test and this evidence exercise Mansio lease expiry,
  requeue, fence/attempt increment, and single ACK on one host only.

## 12. Static baseline rerun and manual vs autonomous distinction

`results/static_control_rerun/` reruns the bounded static baseline (3 worker
processes, fixed plan, deterministic `StaticHandler`, no model calls):
`ok=true`, 18 events, controller enqueued `leaf-0`, `leaf-1`, `synth-0`;
`agent_created_task_ids=[]`, `task_decompose_count=0`; fixed leaf values
10 and 20, sum 30; worker PIDs `2554005`, `2554008`, `2554009`; events
SHA-256 `b7122e263c789dd49f460cc574993e5cc49eb5620004c19cefa51c99d59ee391`.
It is a deterministic static-orchestration control, not a matched model
baseline.

**Manual/scripted versus bounded model-authored in the replication run:**

| Component | Manual/scripted by harness | Bounded model-authored / worker action |
|---|---|---|
| Initial work plan | controller manually enqueued only `objective` | controller did not publish subtask IDs or repositories |
| Decomposition | harness prescribes 4 literature + 1 synthesis topology; controller publishes only objective | agent-1 model called `task_decompose`, chose repositories, task IDs, titles, prompts within that topology |
| Claiming | harness spawned 3 OS processes and board | all 3 workers polled shared `board`, raced `claim_specific` with leases/fences |
| Research/messages/artifacts | harness provided prompts, LocalCas, collector | workers called `claude -p`, produced JSON/markdown artifacts, sent 6 messages + 6 reports |
| Aggregation | none | synthesis worker consumed 4 ACKed dependency artifacts after ACK event 39, claimed at event 42 |
| Static baseline | controller pre-published fixed `leaf-0/leaf-1/synth-0` | no model decomposition; `task_decompose_count=0` |
| SIGKILL test | harness sent SIGKILL and spawned replacement | scripted handler only; not a model decision |

## 13. Hashes and citation audit (replication run)

- `results/SHA256SUMS` verifies **47/47** committed result files
  (`sha256sum -c`), including old `model_live`/`static_control` and new
  `model_live_rerun`/`static_control_rerun`/`sigkill_resume`.
- `model_live_rerun/run/events.jsonl` SHA-256
  `bc726c0f5153f7a6cd825ef22301de95f6cd9b27d4ae8268ff3a2f27f8bd7184`;
  `report.md` SHA-256
  `4abaae185757ca7f72ea42a5ee893f93eb52a4865d4c121d5fd30ea76232072b`;
  report equals synthesis LocalCas artifact content; all 6 artifact export
  SHA-256 values equal LocalCas digests; all 6 raw call file SHA-256 values
  match `summary.json`; raw call totals equal event totals (153,735 tokens,
  `$1.076575`); no `/home` path or secret strings in committed results.
- Citation audit of the replication worker report/artifacts (live checks on
  2026-12-21 CPU/network, `curl -L`): **12 unique URLs extracted, 11 HTTP
  200, 1 HTTP 404** — `temporalio/temporal/main/service/history/historyEngine.go`
  returns 404 (worker path-precision error; disclosed, not a fabricated
  commit).  **4/4 pinned 40-hex commit tokens returned HTTP 200 and equal
  current GitHub `main` HEAD** (`bfe4c247...` Temporal, `99d56b48...` NATS,
  `5fed23ed...` Orleans, `88bcebd3...` LangGraph).  Worker prose claims all
  cited source paths returned 200; this audit records the one 404 as a
  negative citation finding.
- This replication run is implementer verification plus these checks; the
  independent peer audit in Section 9 covered the initial live run at
  `0dcb37e`, not this fresh replication.


## 14. Clean labeled 3-worker live run (`results/model_live_labeled/`)

Run on clean `d7c84e4231382eb5311d40037c48c5fb0e4e2bba` (`source_at_start`
and `source_at_end` both clean; seed `20261221` recorded for harness
bookkeeping only, not deterministic replay; `decomposition_mode =
bounded-model-authored`; raw output root created mode 0700, files 0600).
This is a third live 3-worker run after the review-blocker fixes and is the
authoritative clean labeled run (earlier runs are retained as history).

- **Result:** `ok=true`, `quiescent=true`, no failure; 49 events: 1 enqueue,
  6 claims, 6 `model_call`, 6 renews, 6 artifact publishes, 6 ACKs, 17
  `message_send` (5 task enqueues, 6 messages, 6 reports), 1
  `task_decompose`; 0 error/stale-fence events; all `EVENT_FIELDS` present.
- **Processes/workers:** controller pid `2937607`; three distinct spawned OS
  worker PIDs `2937631` (agent-1), `2937632` (agent-2), `2937633` (agent-3),
  all returncode 0 and matching event `pid`/`owner` fields.  Model calls and
  ACKed tasks: agent-1 = 3, agent-2 = 1, agent-3 = 2.
- **Bounded model-authored decomposition:** controller enqueued only
  `objective`; agent-3 model emitted `task_decompose` with four literature
  subtasks (`temporal-durable-execution`, `nats-jetstream-broker`,
  `ray-distributed-actors`, `langgraph-agent-workflows`) plus dependency-gated
  `synthesis`.  Harness prescribes the 4+1 topology; model chose repositories,
  task IDs, titles/prompts.  Synthesis claim event index 42 follows last
  dependency ACK index 39; report equals synthesis artifact and is 17,666
  characters (17,698 UTF-8 bytes).
- **Usage/cost:** 6 real `claude -p` calls, 19 turns, 131,337 tokens,
  `$0.963145`, 414.005 s wall; requested `sonnet`, gateway-reported
  `muse-spark-open`; no timeout/error/permission denials.  Raw calls:
  `01-agent-3-objective-a1.json` (1 turn, 4,919 tok, $0.054215, 130.25 s),
  `01-agent-1-ray-distributed-actors-a1.json` (3, 14,476, $0.11304, 112.73 s),
  `01-agent-2-nats-jetstream-broker-a1.json` (5, 31,168, $0.20894, 137.04 s),
  `02-agent-3-temporal-durable-execution-a1.json` (5, 48,373, $0.291825,
  132.99 s), `02-agent-1-langgraph-agent-workflows-a1.json` (4, 16,890,
  $0.12753, 63.96 s), `03-agent-1-synthesis-a1.json` (1, 15,511, $0.167595,
  106.97 s).
- **Known limitations:** with `--no-session-persistence`, only gateway
  `modelUsage` (`muse-spark-open`) is captured, not an authoritative
  per-response `message.model`; artifact `base_revision` uses
  `claim.message_id`; `run_config.objective_sha256` hashes the stripped
  objective text (raw `objective.txt` includes trailing newline).

### Full coordination table (clean labeled run)

Each task has fence 1, attempt 1, lease 600,000 ms, revision sequence 1
(enqueue) -> 2 (claim) -> 3 (renew/artifact publish) -> 4 (ACK), with
deterministic task/message ID and owner including PID.  Full event stream:
`results/model_live_labeled/run/events.jsonl`.

| Task | Task/message ID | Worker owner (agent:pid:owner) | Claim rev / lease_until_ms | Renew rev / lease_until_ms | ACK rev / fence / attempt | Artifact digest | Dependencies |
|---|---|---|---|---|---|---|---|
| `objective` | `task-59b6c229c18f25af6d449f5d` | `agent-3:2937633:794ce8ec` | rev 2, `1797899953220` | rev 3, `1797900083473` | rev 4 / 1 / 1 | `sha256:0e3817beb371d76e2cbde7782f28214b59a83b4f3329f77b782ce131e818b73a` | `[]` |
| `temporal-durable-execution` | `task-5ae17be561f81d0dca2a83bb` | `agent-3:2937633:794ce8ec` | rev 2, `1797900083476` | rev 3, `1797900216469` | rev 4 / 1 / 1 | `sha256:b981b6cfdc618de1efb02f7b74a5e2fe89ed27d878b21bb7f4abb3e400e29772` | `[]` |
| `nats-jetstream-broker` | `task-c5dd36693983eb7c609bebcc` | `agent-2:2937632:15813782` | rev 2, `1797900083488` | rev 3, `1797900220530` | rev 4 / 1 / 1 | `sha256:910f8193893b6a626d67d994b9c1f0e56c1fee15e43342dfbb719fea6d1aa22b` | `[]` |
| `ray-distributed-actors` | `task-36b96e3bcb23dda0c6ff3ab8` | `agent-1:2937631:8d116a94` | rev 2, `1797900083488` | rev 3, `1797900196221` | rev 4 / 1 / 1 | `sha256:860f81871a4effbe7ae04b7f5b3942d2e8c5fa483293ffbbe7182fa69b206f1a` | `[]` |
| `langgraph-agent-workflows` | `task-e2168ee850caace8a618a81e` | `agent-1:2937631:8d116a94` | rev 2, `1797900196224` | rev 3, `1797900260181` | rev 4 / 1 / 1 | `sha256:7031e4dfa3cd5d21576917875c32d42cd520b076d779eab41766c5b7331e8bca` | `[]` |
| `synthesis` | `task-7250585c7737c2a8526d17be` | `agent-1:2937631:8d116a94` | rev 2, `1797900260184` | rev 3, `1797900367159` | rev 4 / 1 / 1 | `sha256:127a4ef2527c2fb005e4320ea9e37d02dd460eb27c7747145f42bfff40bffba1` | 4 literature IDs |

Citation audit of this clean run (live `curl -L` on 2026-12-21): 12 unique
URLs, 11 HTTP 200 and 1 HTTP 404
(`raw.githubusercontent.com/ray-project/ray/master/src/ray/gcs/gcs_server/gcs_actor_manager.h`);
5/5 full 40-hex commit tokens HTTP 200 (Temporal `bfe4c247...`, NATS
`99d56b48...`, Ray `70b5dda3...`, LangGraph `88bcebd3...`, Temporal SDK Go
`b0f5397c...`).  The one 404 is disclosed as a worker path-precision defect.

## 15. Live model-worker SIGKILL recovery (`results/model_recovery_live/`)

A real model-worker crash/recovery run was executed on clean `d7c84e4`
(`source_at_start`/`source_at_end` clean; seed `20261221`; raw root mode 0700,
files 0600) using `model_recovery_experiment.py` and predeclared
`MODEL_RECOVERY_TASK.md` (verify `openai/swarm`).  Sequence:

- Enqueue: `task-ca7223f26e139aa3cf27e6df` (`recovery-live`, rev 1, controller
  pid `2959596`).
- Attempt 1 claim: agent-1 pid `2959600`, owner
  `agent-1:2959600:6d1c36f0`, fence 1, attempt 1, revision 2, lease
  `1797899978770`.  The harness observed the in-flight real `claude -p`
  descendant process, then sent SIGKILL to the worker process group
  (`returncode=-9`).  The killed in-flight call's usage/cost are unknown
  (`unknown_cost=true`, `unknown_tokens=true`), never zero.
- Lease wait: 181.438 s until expiry.  Two fresh OS workers (`agent-2` pid
  `2975564`, `agent-3` pid `2975565`) polled the shared board; agent-2 emitted
  `release` `outcome=expired_recovered` `requeued=1`, then claimed attempt 2,
  fence 2, revision 4, lease `1797900160341`, owner
  `agent-2:2975564:171c25cd`.
- Reclaiming model call: `model_call` event rev 4, 32,848 tokens, `$0.19848`,
  78.607 s, model `muse-spark-open`; raw call
  `run/calls/01-agent-2-recovery-live-a1.json` (6 turns, returncode 0,
  requested `sonnet`).  Renew rev 5, lease `1797900238953`; artifact publish
  digest `sha256:66b25692d08c86753f7e2450d22e257e941b25443362260595a02a090e54330f`
  (artifact `artifacts/recovery-live.json`); ACK rev 6 / fence 2 / attempt 2;
  message `message-cfdada04b2e316061f1f9491`, report
  `report-55e71162e05c07b5325a3ee3`.  Collection `ok=true`; agent-3 idle and
  exited returncode 0; 0 error/stale-fence events; all `EVENT_FIELDS` present;
  10 events total; events SHA-256
  `1020c964052ad87c145c076b6008ba8691dd6d15acabef3f25c2332a48416aed`.
- Recovered artifact cites `openai/swarm` commit
  `6af0b4caf37dca4526dfd98e9fbd8ce36e7eeb22` and README URL; live check
  returned HTTP 200 for both the GitHub commit API and raw README.
- Label: **real model-worker in-flight SIGKILL + Mansio lease expiry +
  attempt-2/fence-2 reclaim + real model call + LocalCas artifact + ACK**
  (single host, bounded one-task run).  This is not a multi-host/distributed
  failover or consensus claim; deterministic scripted SIGKILL evidence remains
  separately in `results/sigkill_resume/`.

## 16. Final verification notes

- `results/SHA256SUMS` verifies all committed result files (76 entries at this
  revision), including historical dirs plus `model_live_labeled` and
  `model_recovery_live`.
- `pytest research/background_swarm/tests -o addopts='' -q`: 11 passed
  (includes binary LocalCas artifact collection, agents!=3 rejection, fake-CLI
  live recovery kill/reclaim, SIGKILL scripted resume, shared-board model
  experiment); ruff clean; secret scan clean; artifact verification OK.
- Review-blocker resolution: bounded decomposition labeling (Sections 1–2, 12,
  14), live model-worker recovery (Section 15), binary artifact handling
  (`collect_reports`), `run-bounded --agents != 3` explicit rejection, seed
  recording + 0700/0600 raw output permissions.  Raw archive permissions for
  earlier `/tmp/mansio-bg-swarm-adapter-*` dirs were also restricted to 0700.
- Limits remain single-host, bounded n=1 per run, nondeterministic model
  outputs, no network-filesystem SQLite WAL, no distributed consensus,
  partition, failover, or production guarantee.
