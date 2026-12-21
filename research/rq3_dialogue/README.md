# RQ3 H3.4 — multi-round agent dialogue with causal revision, artifact handoff, and real SIGKILL/resume

Status: bounded live runs completed on monolith and buttercup at clean commit
`eb6801e91bbe21094356c23d79626513c12d14bf`; results and SHA-256 manifest
committed. Single-host SQLite WAL + local CAS per trial only; no distributed
guarantee, no Lambda10/high-load load, no API key stored.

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

## Live results (clean commit `eb6801e91bbe21094356c23d79626513c12d14bf`)

Both hosts ran independent `git init` + pinned commit checkout (`source_dirty=false`
on both), identical CLI arguments, temp DB root `/tmp` (tmpfs), and the same
API key supplied only through process stdin/environment (never written to
disk). Monolith ran first; buttercup then independently reproduced the exact
source commit. Remote temp directories were copied back and removed. No secret
or API key appears in committed results.

| Host | Protocol | Trials | Correct | Calls/trial | Tokens/trial | SIGKILL/trial | Wall mean (ms) | Wall range (ms) | Call p50/p95 (ms) |
| --- | --- | ---: | ---: | ---: | --- | ---: | ---: | --- | --- |
| monolith (Linux 7.2.15, Python 3.14.10) | `mansio_l3` | 3 | 3/3 | 27 | 7059–7278 | 3 | 18536.067 | 18081.469–19198.371 | 659.168 / 783.493 |
| monolith | `queue_plus_app_protocol` | 3 | 3/3 | 27 | 7066–7133 | 3 | 19069.870 | 17784.302–21364.820 | 638.848 / 810.356 |
| buttercup (Linux 7.3.4, Python 3.13.5) | `mansio_l3` | 3 | 3/3 | 27 | 7133 | 3 | 18817.340 | 18716.146–18982.616 | 664.344 / 783.637 |
| buttercup | `queue_plus_app_protocol` | 3 | 3/3 | 27 | 7133 | 3 | 19245.026 | 18969.083–19426.505 | 667.872 / 838.194 |

- **Oracle/correctness:** 12/12 trials passed (`ok=true`), all final values
  `P1=197`, `P2=317`, `P3=425`, 27 causal dialogue messages per trial,
  digest-chained history and review prefixes verified, unauthorized `mallory`
  CAS resolve rejected, final user messages pending. Model calls: 324 total
  (12 trials x 27), exactly matched; no duplicate model call after any SIGKILL.
- **Real SIGKILL evidence:** 36 SIGKILL events total (3 per trial); every
  harness kill appears in `child_runs` with `killed_by_harness=true` and
  `exit_code=-9` (observed signal termination), followed by a fresh child
  process that completed without a second model call. Marker files were written
  after ACK (L3 `after_ack`; baseline after ACK + outbox row), so this tests
  after-ACK durability, not before-ACK at-least-once behavior.
- **Budgets:** all 12 trials `within_budget=true`: max 27 model calls
  (used 27), max 40000 gateway tokens (max used 7278), max 240000 ms wall (max
  used 21364.820), max 512 tokens/call, 3 agents, 3 projects, 9 turns/project,
  seeds `20261221,20261222,20261223`. Cost unavailable (`cost_usd=null`), no
  pricing fields from gateway.
- **Protocol comparison (negative/equivalence):** correctness delta 0.0,
  model-call delta 0, SIGKILL-event delta 0 on both hosts. Token deltas were
  0 on buttercup and -278 over 162 calls on monolith (L3 slightly higher total;
  per-call prompts/budgets are identical, this is model-output variation, not
  a protocol effect). Wall mean deltas (`queue - L3`) were +533.803 ms
  monolith and +427.686 ms buttercup; ranges overlap or nearly touch, call
  p50/p95 differences are small and sign-mixed across hosts (n=3 each); this is
  not a material latency advantage. The explicit minimal-queue baseline
  implements the same semantics in 1152 code lines (queue 182 + app protocol
  259 + shared `artifacts.py` 711) vs L3 production stack 2712 lines
  (workflow-specific 1221; separate L3 crash-seam harness 133).
- **Concrete semantic finding (defect fixed):** real SIGKILL validation
  exposed a shared-journal defect in `AgentWorker.flush_pending_effects`: with
  multiple agents sharing one runtime journal database, a worker polling first
  could deliver another agent's pending reply with the wrong sender identity.
  Fixed in commit `e6e4fc7` by scoping pending-effect reconciliation to the
  mailbox recipient, with regression test
  `tests/test_worker.py::test_flush_pending_effects_scoped_to_recipient_agent`.
  The live results use the fixed runtime; this is a Mansio defect found and
  fixed, not a comparative baseline advantage.
- **Manifest:** `results/MANIFEST.json` and `results/SHA256SUMS` list hashes
  for both hosts' raw `*-run.json` and `*-summary.json`; both host runs record
  the same `git_head`, `source_dirty=false`, probe success, and budgets.

## Caveats and limits

- Bounded workload: 3 projects x 3 rounds x 3 agents = 27 calls/trial, 3 seeds
  per protocol per host, one model (`inkling-2-small`), temperature 0,
  seeds vary only project order. Not a multi-hour or large-agent study.
- Real OS `SIGKILL` is injected at one deterministic point per project (after
  ACK on `bob`'s first reply); power loss, partial disk writes, and crash
  before ACK are covered by other unit tests, not by this live run.
- Dialogue quality is verified structurally (causal `revises` chain, addressed
  `@speaker:` review prefix, non-empty critique, exact ledger history), not by
  an open-ended semantic judge.
- Both protocols share `LocalCas`, prompt/response builders, fake/real model
  adapter settings, budgets, and the same child-process parent harness; the
  baseline is deliberately given the explicit application protocol needed for
  a fair comparison, not a strawman.
- Model token usage varies slightly due to nondeterministic reasoning output;
  cost is unavailable.
- Single-host SQLite WAL + local CAS per trial; no multi-host/distributed
  claim. Storage contract portability gaps and the remote/multi-host plan
  remain as documented in `research/rq3_longhorizon/README.md` and
  `docs/architecture/storage-contract.md`.

## Reproduce

```bash
PYTHONPATH=src:. python -m pytest research/rq3_dialogue/tests/test_dialogue.py -q
PYTHONPATH=src:. python -m research.rq3_dialogue.runner \
  --out research/rq3_dialogue/results/run.json --db-root /tmp \
  --adapter rosetta --model inkling-2-small \
  --seeds 20261221,20261222,20261223 --projects P1,P2,P3 \
  --max-call-tokens 512 --max-total-tokens 40000 --max-wall-ms 240000 \
  --worker-max-turns 100
PYTHONPATH=src:. python -m research.rq3_dialogue.analyze \
  --results research/rq3_dialogue/results
PYTHONPATH=src:. python -m research.rq3_dialogue.make_manifest \
  --results-dir research/rq3_dialogue/results
```

`analyze.py` expects `run.json` in `--results`; the committed per-host files
are `monolith-run.json`/`monolith-summary.json` and
`buttercup-run.json`/`buttercup-summary.json`.
