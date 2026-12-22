# Background swarm coordination adapter

Minimal adapter for running a bounded, real multi-process background swarm on
Mansio v1.  It lives entirely under `research/background_swarm/` and composes
the public `Mailbox`, `Envelope`, `LocalCas`, and SQLite WAL contracts.  It does
not change `src/mansio_v1` or add a new architecture layer.

## What it provides

- Real task publication through `Mailbox.enqueue` with typed `Envelope` bodies.
- One OS process per agent.  Each process has its own `Mailbox` connection and
  `LocalCas` catalog access.
- Dependency-gated claims: workers scan `Mailbox.list_messages(...)` for pending
  messages and call `Mailbox.claim_specific(...)` only when every dependency
  task/message is `acked`.
- Delegation and mailbox communication: a handler returns `subtasks` (with
  dependencies and chosen recipients) and `messages`; reports go to the
  configured collector mailbox.
- Atomic ACK + successors: each handled message is renewed, its artifact is
  published, then `Mailbox.ack_with_messages` atomically ACKs the claim and
  enqueues the report, subtasks, and messages with deterministic IDs.
- Artifact/report collection through `LocalCas.resolve`, including dependency
  result artifacts for synthesis tasks.
- Shared JSONL event stream (`events.jsonl`) with every field requested by the
  background-swarm experiment:
  `ts_ms`, `host`, `pid`, `agent_id`, `owner`, `op`, `message_id`, `task_id`,
  `parent_task_id`, `dependencies`, `fence`, `revision`, `attempt`,
  `lease_until_ms`, `artifact_digest`, `recipient`, `model`, `tokens`,
  `cost_usd`, `wall_ms`, `outcome`.
- Ops emitted: `enqueue`, `claim`, `renew`, `ack`, `release`, `stale_fence`,
  `artifact_publish`, `message_send`, `task_decompose`, `model_call`, `error`.
- Distinguishes static/manual decomposition from self-organization:
  - `static`: the controller publishes the complete fixed plan up front; workers
    never emit subtasks (`task_decompose_count == 0`).
  - `self-organizing`: the controller publishes one objective root; the worker
    handling it emits leaf subtasks plus a synthesis subtask depending on the
    leaves.  A worker-created task is therefore visibly different in
    `controller_enqueued_task_ids` versus `agent_created_task_ids`.
- Optional crash/restart: workers call `recover_expired` for their recipient
  before claiming; an expired claim is reclaimed by a fresh process after the
  lease expires.  Deterministic output IDs and content-addressed artifact
  publication make a retry idempotent for deterministic handlers.  External
  side effects inside a handler must be idempotent or externally guarded.

## Files

- `protocol.py`: envelope-internal JSON protocol, deterministic IDs, shared
  event logger/reader.
- `handlers.py`: `HandlerOutcome`, `Subtask`, `MessageDraft`, `SwarmRequest`,
  built-in `StaticHandler` and deterministic `SelfOrganizingHandler`.
- `adapter.py`: `SwarmWorker`, `publish_task`, `collect_reports`.
- `cli.py`: `publish`, `run-agent`, `collect`, `run-bounded`.
- `experiment.py`: bounded static/self-organizing multi-process runner.
- `model_handler.py` + `model_experiment.py`: real `claude -p` worker handler and
  bounded 3-process live runner (bounded model-authored decomposition:
  harness-prescribed 4-literature + 1-synthesis topology; model chooses
  repositories, task IDs, titles, prompts).
- `sigkill_resume_experiment.py`: scripted-handler SIGKILL/lease-reclaim
  evidence runner.
- `model_recovery_experiment.py` + `MODEL_RECOVERY_TASK.md`: live model-worker
  in-flight SIGKILL/lease-expiry/reclaim runner.
- `tests/`: real subprocess end-to-end, dependency-gating, model usage/cost
  logging, SIGKILL lease-reclaim tests.

## Commands

Run from the repository root with `src` importable (`PYTHONPATH=src:.` or an
installed package):

```bash
# Bounded reproducible run (3 agent processes per mode):
PYTHONPATH=src:. python -m research.background_swarm.cli run-bounded \
  --outdir /tmp/swarm-bounded --mode both --agents 3 --timeout 60

# Publish one task:
PYTHONPATH=src:. python -m research.background_swarm.cli publish \
  --db /tmp/run/mansio.db --task-id leaf-0 --recipient agent-1 \
  --objective "Complete leaf" --payload '{"work": 10}' \
  --events /tmp/run/events.jsonl

# Start one agent process (run one command per agent, or from a script):
PYTHONPATH=src:. python -m research.background_swarm.cli run-agent \
  --agent-id agent-1 --db /tmp/run/mansio.db --cas-root /tmp/run/cas \
  --collector collector --peers agent-1,agent-2,agent-3 \
  --events /tmp/run/events.jsonl --mode static --handler static \
  --lease-ms 10000 --poll-interval 0.02 --stop-file /tmp/run/stop

# Collect report messages and resolve/verify artifacts:
PYTHONPATH=src:. python -m research.background_swarm.cli collect \
  --db /tmp/run/mansio.db --cas-root /tmp/run/cas --collector collector
```

`run-bounded` writes per-mode `events.jsonl`, `summary.json`, mailbox/CAS
state, and one log per agent process.  It exits nonzero unless all expected
tasks are acked, reports/artifacts resolve, worker PIDs are distinct, and the
mode provenance matches.

## Plugging in a model/CLI agent handler

Pass `--handler path/to/module.py:factory` to `run-agent`.  The factory is
called as:

```python
factory(agent_id=..., collector_id=..., peers=..., mode=...) -> handler
```

`handler(request: SwarmRequest) -> HandlerOutcome`.  The request carries the
objective, `task_id`, `parent_task_id`, `dependencies`, `payload`, `depth`,
`kind`, sender/recipient, any input artifact bytes, and
`dependency_results` (acked dependency results plus resolved artifact bytes).

A model-backed handler can invoke its model/CLI and return:

```python
HandlerOutcome(
    report_text="...",
    artifact=b'{"...": "..."}',       # optional; published via LocalCas
    artifact_media_type="application/json",
    subtasks=(
        Subtask(
            task_id="child-0",
            recipient="agent-2",
            objective="...",
            dependencies=("other-task",),  # optional dependency gate
            payload={"work": 1},
        ),
    ),
    messages=(MessageDraft(recipient="agent-3", text="coordination note"),),
    model="claude-...",
    tokens=1234,
    cost_usd=0.0123,
    wall_ms=850,
    outcome="completed",
)
```

`model`, `tokens`, `cost_usd`, and `wall_ms` are emitted in a `model_call` event
and on the task's `ack` event.  If the runner has multiple model calls, aggregate
them in the returned fields (the adapter records one summary `model_call` per
claimed task).  A message-handling handler receives `kind == "message"`; return
`HandlerOutcome(outcome="message", emit_report=False)` for a pure mailbox
communication.

## Dependency semantics

Task dependencies are strings naming either a task ID or a mailbox message ID.
A pending message is claimable only when every dependency row is `acked` in the
same mailbox database.  Blocked messages stay `pending` until their dependencies
are acknowledged; they are not claimed and then released.  For a dependent
task, the worker resolves the dependency's ACK result and artifact using
`LocalCas` and passes them in `request.dependency_results`.

## Shared-board self-claim and real model-worker experiment

`SwarmWorker(..., board_id="board")` / `run-agent --board-id board` lets
multiple agent processes poll the same shared `board` mailbox plus their own
agent inbox.  Each worker still claims atomically with
`Mailbox.claim_specific(candidate.id, candidate.recipient, owner,
lease_ms=...)`; a task published to `board` is therefore claimed by one
competing worker, while the controller does not pre-assign a worker.  Claims
keep owner/fence/revision/attempt/lease fields and every event remains in the
shared JSONL stream.

The `model` handler (`--handler model`, implemented in `model_handler.py`)
uses a real Claude Code headless CLI (`claude -p --output-format json --tools
Bash --allowedTools Bash --permission-mode dontAsk --safe-mode
--strict-mcp-config --model sonnet --max-turns 18 --max-budget-usd 1.2
--no-session-persistence`) for each claimed task.  It saves every raw call
(prompt hash, stdout/stderr, usage, reported model, cost, wall time) under
`--calls-dir`; parse/validation failures retry up to `--parse-retries`.
Objective tasks decompose the open-ended objective into worker-created
literature tasks plus a dependency-gated synthesis task; literature tasks
return evidence JSON; synthesis consumes acked dependency artifacts and emits
markdown; worker updates are sent as Mansio messages to the collector (with the
model's intended recipient recorded in payload) and evidence artifacts are
published through LocalCas with explicit reader ACLs.

Bounded live command (predeclared objective in `MODEL_OBJECTIVE.md`):

```bash
PYTHONPATH=src:. python -m research.background_swarm.model_experiment \
  --outdir /tmp/mansio-background-swarm-adapter-model \
  --objective-file research/background_swarm/MODEL_OBJECTIVE.md \
  --agents 3 --timeout 900 --lease-ms 600000 --model sonnet \
  --model-max-turns 18 --max-budget-usd 1.2 --call-timeout-s 300 \
  --parse-retries 2

# Scripted SIGKILL lease-reclaim evidence (no model calls):
PYTHONPATH=src:. python -m research.background_swarm.sigkill_resume_experiment \
  --outdir /tmp/mansio-bg-swarm-sigkill --lease-ms 1200 --timeout 30

# Live model-worker SIGKILL/lease-reclaim evidence (real claude -p):
PYTHONPATH=src:. python -m research.background_swarm.model_recovery_experiment \
  --outdir /tmp/mansio-bg-swarm-recovery-live \
  --task-file research/background_swarm/MODEL_RECOVERY_TASK.md \
  --lease-ms 180000 --timeout 600 --model sonnet --model-max-turns 8 \
  --max-budget-usd 0.8 --call-timeout-s 180 --parse-retries 2 --seed 20261221
```

Predeclared scope: 3 separate OS worker processes; controller publishes only
the one `objective` task to `board`; bounded model-authored decomposition
prescribes 4 literature tasks plus 1 synthesis task (6 tasks, one model call
per task attempt, retries bounded by `--parse-retries`) and the model chooses
the repositories, task IDs, titles, and prompts; caps wall 900 s, lease 600 s,
per-call max 18 turns / $1.2, single host.  `--seed` is recorded for harness
bookkeeping only (model sampling/timing are nondeterministic); raw output dirs
are restricted to owner-only 0700/0600 permissions.  `run-bounded --agents`
accepts only 3 and rejects other counts explicitly.  Static orchestration is distinct and tested via
`run-bounded --mode static`: the controller publishes the complete fixed plan,
`task_decompose_count == 0`, and `agent_created_task_ids == []`; the live model
run has `controller_enqueued_task_ids == ["objective"]` and worker-created
`agent_created_task_ids`.  `model_experiment` writes `events.jsonl`,
`summary.json`, `run_config.json`, `report.md`, raw calls, artifact exports,
and worker logs; it is a bounded feasibility experiment, not a performance or
distributed-systems claim.

## Limits

- Single-host SQLite WAL mailbox and local filesystem `LocalCas`; no network
  filesystem, distributed consensus, or failover claims.
- Claims are leased; handlers that outlive `--lease-ms` must be treated as
  retryable.  The adapter renews immediately before ACK, not continuously.
- Deterministic IDs make retried deterministic handlers idempotent; a
  nondeterministic model handler that retries after a crash may produce a
  different artifact/report content, while duplicate mailbox IDs with different
  content are rejected by `IdConflict`.
- The bounded `static` and `self-organizing` plans are small coordination
  smoke tests, not a matched-budget performance study; experiment budgets and
  seeds remain the caller's responsibility.
- Live model recovery uses one host and sequential/competing local processes;
  it demonstrates Mansio lease expiry, fence/attempt increment, LocalCas
  publish, and single ACK after SIGKILL of a worker and its in-flight CLI
  child.  It is not distributed consensus, network partition, or failover
  evidence; artifact `base_revision` intentionally records
  `claim.message_id` in this adapter.
