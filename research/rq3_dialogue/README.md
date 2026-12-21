# RQ3 H3.4 — multi-round agent dialogue with causal revision, artifact handoff, and real SIGKILL/resume

Status: predeclared harness and method; live results appended after clean-commit
runs on monolith and buttercup. Single-host SQLite WAL + local CAS only; no
distributed guarantee, no Lambda10/high-load load, no API key stored.

## Predeclared hypotheses

Workload: 3 agents (`alice`, `bob`, `carol`), 3 projects (`P1`, `P2`, `P3`),
3 dialogue rounds x 3 agents = 9 turns per project, 27 model turns per trial.
Each agent reads the previous speaker's review, addresses that speaker by name
(`@<previous-speaker>:`), computes the next deterministic value, and revises a
digest-chained JSON ledger artifact containing the full dialogue history. A
real OS `SIGKILL` is delivered by the parent harness after ACK once per project
(on `bob`'s turn 1) and a fresh worker process resumes.

- **H3.4a (correctness/durability):** both protocols complete every trial with
  oracle-verified causal reply links, dialogue history, artifact digests,
  recipient-only CAS access, adverse-reader rejection, and final values, with
  exactly 27 model calls and 3 SIGKILL/resume events per trial, inside matched
  budgets. No lost reply and no duplicate model call after after-ACK SIGKILL.
- **H3.4b (semantic equivalence/advantage):** the fair minimal queue plus
  explicit application protocol can implement the same durable semantics
  (typed envelope, causal reply id, CAS artifact publication, outbox written
  before ACK, resume dispatcher). If both protocols satisfy H3.4a, report
  equivalence; if one fails or has a concrete semantic difference, report it
  with exact evidence. No advantage is assumed.
- **H3.4c (cross-host replication):** the same commit and identical arguments
  run independently on monolith and buttercup; correctness, calls, tokens, and
  crash accounting should match; wall/call latencies are exploratory with n=3
  seeds per protocol per host.
- **Runtime defect found during harness validation (fixed before live runs):**
  when multiple `AgentWorker` instances share one runtime journal database, a
  worker polling first could flush another agent's pending effect and enqueue
  the reply with the wrong sender identity. Commit `e6e4fc7` scopes pending
  effect recovery to the mailbox recipient and adds a regression test
  (`tests/test_worker.py`). The live comparison uses the fixed runtime; this is
  reported as a discovered Mansio defect, not as a baseline advantage.

## Workload and oracle

- Projects: `P1` base `6*7`; `P2` base `8*9`; `P3` base `9*11`. Turn k>=1
  applies deterministic operations `+1, *2, -3, +5, +7, *2, -4, +11` to the
  previous value; expected final values are `P1=197`, `P2=317`, `P3=425`.
- Producer sequence per project: `alice, bob, carol` repeated for 3 rounds;
  next recipient is the next speaker, final message recipient is `user`.
- Each model call returns two lines: an integer value and a review line
  starting with `@<previous-speaker>:` followed by at least 3 characters.
  `response_builder` validates format and builds the ledger artifact with
  `project, turn, round, author, value, prev_digest, final, history`, where
  `history` holds every prior turn's `turn, author, value, review`.
- Oracle `verify_messages` verifies unique causal successors from
  `task-{project}` via `revises`, sender/recipient, hop, no retraction,
  artifact digest, exact ledger JSON/history, review addressing prefixes,
  message text == latest review, `mallory` unauthorized CAS rejection, and
  final values. It does not pretend to judge open-ended critique quality.

## Protocols compared

Both protocols run under the same parent process harness and the same child
process model (one child process cycles the three agents sequentially; the
parent observes a marker written after ACK and sends `SIGKILL`, then starts a
fresh child process). Both share the same prompts, response builder, Rosetta
model parameters, `LocalCas` artifact store, and budgets.

1. **`mansio_l3`:** real `AgentWorker` + `Envelope` + `LocalCas` + SQLite WAL
   `Mailbox` + effect journal. `DialogueCrashWorker` overrides `_on_stage` at
   `after_ack`, writes `crash-<project>.json`, and waits for parent `SIGKILL`.
   The replacement process's workers call `poll_once()`, which flushes the
   committed pending effect and delivers the reply without a new model call.
2. **`queue_plus_app_protocol`:** `MinimalQueueA` (enqueue/claim/lease/fence/
   ACK/release only) plus `baseline_child.py` implementing typed envelope
   validation, causal `revises`, deterministic reply ids, CAS publish/resolve,
   and `app_outbox` row written before ACK. After `SIGKILL`, the replacement
   process runs `resume_pending()` and dispatches the outbox row without a new
   model call.

Matched run budgets: 3 agents, model `inkling-2-small`, temperature 0,
`max_tokens=512` per call, request timeout 20 s, lease 25000 ms, L3 worker
wake budget `max_turns=100` per agent (non-binding; baseline has no equivalent
wake cap under the trial cap), max 27 model calls/trial, max 40000
gateway-reported tokens/trial, max 240000 ms wall/trial.
Seeds `20261221,20261222,20261223` (seeds vary project order only; temperature
0 and deterministic prompts). Each protocol/seed is one trial; per host 2
protocols x 3 seeds = 6 trials; monolith and buttercup run independently.

## Reproduce

```bash
PYTHONPATH=src:. python -m pytest research/rq3_dialogue/tests/test_dialogue.py -q
PYTHONPATH=src:. python -m research.rq3_dialogue.runner \
  --out research/rq3_dialogue/results/run.json --db-root /tmp \
  --adapter rosetta --model inkling-2-small \
  --seeds 20261221,20261222,20261223 --projects P1,P2,P3
PYTHONPATH=src:. python -m research.rq3_dialogue.analyze \
  --results research/rq3_dialogue/results
```

The Rosetta API key is read from the process environment only and is never
written into results, logs, or committed files.

## Live results (filled after clean-commit runs)

Pending clean-commit runs on monolith and buttercup.
