# Mansio-backed open-ended literature swarm — live model run report

**Date:** 2026-12-21
**Branch / PR:** `research/background-swarm-adapter` (draft PR #628)
**Run source:** `affaec4777f9d965dec2216089cb98552a60bf09`
(clean tree at start and end; recorded in `results/model_live/summary.json`).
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
- **Dynamic self-claim and decomposition:** the controller enqueued **only**
  one `objective` task (`controller_enqueued_task_ids == ["objective"]`);
  the worker claiming the objective autonomously chose the repositories and
  emitted 4 literature subtasks plus one dependency-gated synthesis subtask
  (`task_decompose_count == 1`; `agent_created_task_ids` = 5 tasks) through
  `ack_with_messages`.  No subtask IDs or repository decomposition were
  pre-published by the controller.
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
| Objective decomposition | **Autonomous worker model** | `task_decompose` event from `agent-3`; 4 literature + 1 synthesis task chosen by model |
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
  tasks; 3 real model worker processes each executed model calls.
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
- No crash/fault injection in this live model run (deterministic crash/restart
  test covers lease reclaim in `tests/test_swarm_crash_restart.py`).
- Independent peer audit of the live model run completed on 2026-12-21
  (verdict: PASS, no blockers; see Section 9).  This report records
  implementer verification, raw evidence, and the audit verdict.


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
