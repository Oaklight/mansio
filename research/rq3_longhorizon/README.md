# RQ3 H3.3 — bounded long-horizon multi-turn collaboration study

Status: bounded live run completed and committed; **not** a multi-hour or
production-scale study, and **not** distributed/multi-host evidence.

## Question and predeclared hypotheses

Workload: three overlapping agents (`alice`, `bob`, `carol`), two projects
(`P1`, `P2`), six causal turns per project (12 model turns per trial). Each
turn returns a digest-chained JSON artifact, revises its predecessor message
id, and hands the artifact to the next agent. A crash is injected after ACK
(on `bob` in L3; at the same stage-1 point in the baseline) once per project,
and the replacement worker must resume without a duplicate model call.

Hypotheses declared before the live run:

- **H3.3a (correctness):** Mansio L3 and the minimal reliable queue plus an
  explicit application protocol both reach 100% on the deterministic oracle
  under equal budgets, or L3 does not do worse.
- **H3.3b (cost/tokens):** with the same prompts, response builder, model,
  and temperature, both protocols perform the same number of model calls and
  consume the same tokens; L3 should show no token/call advantage on this
  workload.
- **H3.3c (code):** the explicit baseline needs substantially less code
  because it is a compact workload-specific protocol over `MinimalQueueA` and
  reuses the same `LocalCas`; L3 provides a general typed runtime.
- **H3.3d (latency):** wall time is exploratory with n=2 trials per protocol;
  no material latency advantage is expected or claimed.

## Protocols compared

- **`mansio_l3`:** real `AgentWorker` + `Envelope` + `LocalCas` effect journal
  + SQLite WAL `Mailbox` (`src/mansio_v1/worker.py`, `mailbox.py`,
  `envelope.py`, `artifacts.py`, `runtime.py`). The harness uses
  `CrashAfterAckWorker`, a test seam that raises after the ACK stage.
- **`queue_plus_app_protocol`:** `MinimalQueueA` from
  `research/minqueue_baseline/baseline_queue.py` (enqueue/claim/lease/fence/
  ack/release only) plus the explicit application protocol in
  `queue_baseline_app.py`: typed envelope validation, causal `revises` chain,
  deterministic message ids, artifact publish/resolve through the same
  `LocalCas`, and an `app_outbox` table for reply recovery after a crash
  between ACK and dispatch.
- Both protocols use the same `prompt_builder`/`response_builder`,
  `RosettaChatAdapter` (`inkling-2-small`, temperature 0, max_tokens 128,
  timeout 20 s, TLS connect-to public gateway), and `MeasuringAdapter`
  wrapper. Seeds `20261220` and `20261221`; projects `P1` and `P2` (one seed
  runs them in reverse order). Two seeds x two protocols = four trials, 12
  model calls per trial (48 calls total), plus one adapter probe recorded
  separately.

## Live result (2026-12-21)

Provenance: clean source at commit `7b3a3505006155551f115ac58cc783f76cb72196`
(`source_dirty=false`), host `pding-x1` (Linux 6.18.68-2-lts x86_64, Python
3.14.10), temp DB root on `/var/tmp` (`btrfs`, removed after run). Probe:
HTTP 200, `finish_reason=stop`, 60 tokens (prompt 20, completion 40,
reasoning 32), capabilities `safe_point=verified`.

All four trials passed (`ok=true`, oracle 100%, 12 model calls, 2 crash
events, final values `P1=95`, `P2=155`, no errors):

| Protocol | Trials | Correct | Calls/trial | Token total | Wall mean (ms) | Wall range (ms) | Call p50 (ms) | Call p95 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | --- | --- | --- |
| `mansio_l3` | 2 | 2/2 | 12 | 1812 | 6717.314 | 6557.540–6877.087 | 510.409 / 514.812 | 553.981 / 541.259 |
| `queue_plus_app_protocol` | 2 | 2/2 | 12 | 1812 | 6739.134 | 6734.618–6743.650 | 522.068 / 516.579 | 582.222 / 554.697 |

- Correctness delta (`queue - L3`): 0.0; model calls delta 0; token delta 0
  (both 852 prompt + 960 completion; reasoning tokens included by the gateway
  metadata are part of completion totals as reported).
- Call p50/p95 differ by <2 ms between protocols (n=2; raw per-call ranges overlap).
- Wall mean delta (`queue - L3`): +21.820 ms; ranges nearly coincide (queue
  trial range is 6734.618–6743.650 ms) and the difference is tiny relative to
  per-call network/model variance. Not evidence of a latency difference.
- Cost: unavailable (`cost_usd=null`); the gateway exposes no pricing fields.
- Code size (non-blank, non-comment, docstring-excluded): L3 production stack
  2709 lines (`mailbox.py` 723, `db.py` 57, `artifacts.py` 711,
  `envelope.py` 128, `runtime.py` 275, `worker.py` 815); L3 workflow-specific
  subset (`envelope.py`+`runtime.py`+`worker.py`) 1218 lines. Baseline:
  `BaseQueue`+`MinimalQueueA` 182 + explicit app protocol 279 + shared
  `artifacts.py` 711 = 1172. Note: full-module L3 counts include generic
  features unused by this workload; the baseline app protocol is tailored to
  this workload and is not a general runtime.
- Negative/equivalence result: on this bounded workload, the fair minimal
  queue + explicit app protocol achieved the same correctness, calls, tokens,
  and overlapping latency at lower code size. This preserves the prior
  negative/no-benefit finding and does not show a Mansio advantage.

## Reproduce

```bash
PYTHONPATH=src python -m research.rq3_longhorizon.run_experiment \
  --out research/rq3_longhorizon/results
PYTHONPATH=src python -m research.rq3_longhorizon.analyze \
  --results research/rq3_longhorizon/results
```

Deterministic harness tests (no network): `PYTHONPATH=src python -m pytest
research/rq3_longhorizon/tests/test_rq3.py -q`.

## Confounds and limits

- Bounded chain: 2 projects x 6 turns, 3 agents, 2 seeds, one model, one
  temperature; seeds vary only project ordering (temperature 0, deterministic
  prompts). Not a multi-hour, large-agent, or self-hosting study.
- Crash injection is deterministic at one stage (`after_ack` / stage-1 ACK)
  and simulated in-process; process-kill, power loss, and partial disk writes
  are covered by unit tests elsewhere, not by this live run.
- Baseline shares `LocalCas` and the same prompt/response builders; a baseline
  without L3-style typed envelopes could fail differently, but this baseline
  was deliberately given the explicit protocol needed for a fair comparison.
- Token usage is gateway-reported; no cost/pricing is available.
- Code-line counts exclude tests/harness, include generic features in full L3
  modules, and favor the workload-specific baseline; they are descriptive,
  not a universal productivity claim.
- SQLite WAL and local CAS are single-host components. This experiment runs
  all processes on one host and makes no distributed guarantee.

## Storage contract portability gaps and multi-host plan

The loopback PostgreSQL 16 study (`research/backend_contract/`) validates only
the core claim/lease/fence/ack/release/replay/recovery subset. Remaining
portability gaps before any multi-host claim:

1. **Incomplete backend parity:** additive L1 APIs (`ack_with_messages`,
   `fenced_transaction`), sender/recipient queries needed by L2/L3, and
   `Mailbox` schema/PRAGMA behavior are not implemented or tested on the
   PostgreSQL backend.
2. **Clock authority:** the contract uses caller wall-clock time for lease
   expiry; a multi-host backend needs a defined time source (DB server clock
   or bounded-skew leases) and explicit clock-skew tests.
3. **Network/failure semantics:** no tests for dropped connections, ambiguous
   ACK responses, serialization/retry errors, failover, replication lag,
   partition/split-brain, or stale-leader fencing (epoch); advisory locks and
   `SELECT ... FOR UPDATE` are only exercised on loopback.
4. **Artifact and journal locality:** `LocalCas` and `AgentWorker`'s effect
   journal are local SQLite/filesystem stores; multi-host handoff needs a
   shared, access-controlled artifact store and backend-neutral journal or
   explicit cross-host fencing.
5. **Concurrency/deadlock:** multi-message atomic transitions need
   deterministic lock ordering and deadlock/retry tests under real network
   latency and contention.
6. **Operations/security:** auth/TLS, connection pooling, backup/restore,
   and sustained-load behavior are untested and out of current evidence.

Planned bounded remote/multi-host experiment (after the PG loopback subset):
implement the full additive L1 contract on `PgBackend`; run the contract suite
including injected connection loss and retry/serialization failures; place
PostgreSQL and `LocalCas` stand-ins on separate hosts over real TCP; run 2+
worker hosts through crash/restart, stale-claim reclaim, clock-skew, and
network-partition cases with pre-registered stop conditions and no Lambda10 or
production load; measure duplicate effects, oracle correctness, latency, and
lease anomalies. Only evidence from that experiment can support a multi-host
topology claim; until then, all claims remain scoped to single-host and
loopback evidence, and no distributed guarantee is claimed.
