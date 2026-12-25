# N1 cross-harness handoff design

## Scope and non-claims

Paper I issue #724 asks whether a durable task record, rather than a worker's
private session or transcript, can continue a task across different kinds of
worker harness. This directory is a new, self-contained research harness. It
uses the public `Mailbox`, `AgentWorker`, `RuntimeAdapter`, and `LocalCas`
contracts and does not change production semantics. The offline adapters are
deterministic scripted workers, not model-backed agents. No live call, lambda10
formal cell, A7 launch, paid expansion, or paper-repository edit is part of this
change.

The narrow distinction is **task identity + fenced ownership + selective
task-state handoff across heterogeneous adapters without transcript coupling,
without requiring a workflow-service stack**. It is not a first-of-kind claim.
Temporal, DBOS, Beldi, Restate/Apiary, Orcha, MPAC, ATP, A2A/MCP, agent teams,
and shared-store coordination remain relevant prior art for durable identity,
leases, fencing, messaging, or retries. This experiment supplies bounded
mechanism evidence only.

## Durable record and adapters

`record.py` defines a versioned JSON task record in the public content-addressed
store. Its seven required-state bits are task identity, decisions, open
questions, dependencies, attempts, content-addressed artifact references, and
current step. Each adapter receives the record bytes through the existing
`TurnRequest.artifact_content` path and returns an updated record through the
existing `ArtifactPayload` path. The worker, rather than an adapter, owns claim,
lease renewal, fenced journal commit, ACK, and deterministic reply creation.

`ScriptedCliAdapter` models a fresh CLI invocation with no retained session.
`ScriptedSessionAdapter` models a multi-turn chat/session runtime with a private
in-memory session and an explicitly unsupported, failing `resume` operation.
They have different capability records and different result text. Neither has a
model client. A new session adapter instance cannot resume the old instance's
private session; the only input is the durable request and verified CAS bytes.

The normal workload has two steps and both directions: CLI/alpha to
session/beta (AB), and session/beta to CLI/alpha (BA). Fault workloads have one
step and use a CLI original with a session successor (or the reverse in the
matched manual relay). All arms use the same record schema, synthetic workload,
seeds, lease, attempt cap, and fault points. The injected clock makes lease
expiry and recovery delay deterministic.

## Fault and detection controls

The durable runner uses the worker's existing stage seam only in a test subclass
to raise `SimulatedCrash`. It covers:

- double launch: two same-recipient workers race a claim while the first adapter
  is blocked; only the claim winner may invoke and ACK;
- graceful release: a claimed worker requests stop before invocation and fenced
  release returns the row to pending;
- lease expiry: a crash before invocation followed by reclaim after the lease;
- crash after external effect: the scripted adapter has been invoked, then a
  crash is raised at `after_invoke`, before journal commit; the successor repeats
  the invocation and commits once;
- stale resume: the original adapter expires its lease and lets a different-kind
  successor commit; the original then attempts renew/ACK and must be rejected.

At-least-once adapter invocation before journal commit is reported as external
effect repetition, not hidden. Duplicate committed effects/ACKs, stale ACK
rejections, orphan/lost tasks, and artifact integrity are separate metrics.

The manual relay copies the same snapshot bytes once into a workspace and calls
the same scripted adapters directly. It has no durable claim, lease, fence, or
journal. It deliberately permits duplicate launches and stale commits so the
matched control can falsify the claimed ownership distinction. Negative or
mixed outcomes are retained.

The transcript positive control deliberately adds the synthetic key
`a_private_transcript` to the first adapter's output and requires the second
session adapter to consume it. The analyzer scans record structure for that
synthetic channel; it does not inspect real transcripts. The missing-channel
mutant requires the same channel but receives none and must fail completion.
These are detection controls, not performance baselines.

## Evidence and reproducibility

`runner.py` writes raw JSON with source SHA-256 pins, git head, every cell/seed,
events, errors, final records, and derived metrics. `analyzer.py` independently
derives the summary. Temporary SQLite/CAS work directories are removed after
each offline run; committed raw evidence and SHA-256 manifests are preserved.
The summary explicitly says `formal: false`, `live_calls: 0`, and that it is not
live-model, lambda10/A7, speed, or superiority evidence.
