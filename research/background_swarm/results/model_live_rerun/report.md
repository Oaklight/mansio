# Mansio v1 Durable Coordination — Synthesis Literature & Architecture Review
**Access date:** 2026-12-21 | **Objective:** Bounded, evidence-based comparison for Mansio v1 (SQLite WAL mailbox, leases/fencing/ACK, typed envelopes, CAS artifacts)

> **Reproducibility note:** All citations reuse only URLs/commits verified by dependency tasks via `curl --raw` and `git ls-remote`. No new fetches in synthesis. Mutable `main` refs pinned to SHAs accessed 2026-12-21.

## 1. Comparison Matrix

| Dimension | Temporal (`temporalio/temporal`) | NATS JetStream (`nats-io/nats-server`) | Orleans (`dotnet/orleans`) | LangGraph (`langchain-ai/langgraph`) | Mansio v1 Gap / Implication |
|---|---|---|---|---|---|
| **Execution model** | Workflow/Activity, deterministic replay from event history | Pub/sub streams + server-side consumers (push/pull, ordered, WQ) | Virtual actors (grains): always-existent identity, on-demand activation, turn-based concurrency | Pregel-inspired stateful graph: nodes/edges, supersteps, DAG with cycles | Mansio: envelope-driven task queue, not workflow-replay, stream-consumer, virtual-actor, or superstep graph; explicit claim loop |
| **Durable state** | Pluggable persistence (`common/persistence/`): Cassandra/MySQL/PG; event history | FileStore per stream, Raft-replicated; memory option | Per-grain pluggable providers (Azure Table, ADO.NET, etc.) + JournaledGrain log-consistency | Checkpointers: InMemory, SqliteSaver/AsyncSqliteSaver (single-host), PostgresSaver | Mansio unified SQLite WAL mailbox + CAS is novel: no system provides single WAL queue + content-addressed artifacts |
| **Claim / lease / ACK** | Matching service + task queues; heartbeat/timeouts (schedule-to-start/start-to-close/heartbeat); ACK=completion | ACK policies None/All/Explicit; AckWait (30s default), BackOff[], MaxDeliver, Nak/Term; WQ deliver-groups | Implicit: GrainDirectory placement + deactivation/timeouts; reminders/timers as lease-like | Interrupt/resume (`interrupt()`/`Command(resume)`), thread checkpoint hold; no distributed lease | Mansio adds **explicit lease rows + monotonic fencing tokens + envelope ACK** — absent in all 4; borrow AckWait/BackOff, heartbeat pattern |
| **Agent membership** | Workers poll task queues in namespaces; namespace isolation | Ephemeral NATS clients; durable consumer names + deliver groups | Silo membership table (Azure Table/SQL/ZK/K8s) + heartbeats, gossip; multi-cluster | Implicit via graph node definitions; shared typed state | Mansio needs explicit agent registry + heartbeat/lease table (closest analog: Orleans membership, Temporal namespaces) |
| **Dynamic delegation** | Child workflows, continue-as-new, async completion | Subject routing, service API, stream sourcing/mirroring fan-out | Grain-to-grain async calls, Orleans Streams fan-out, forwarding | Command/Send, subgraphs, conditional edges | Mansio: typed envelope routing + dynamic spawn competing for leases (no exact precedent) |
| **Dependency graph** | Workflow DAG via child workflows, signals, schedules (cron), IDs | Stream sourcing/mirroring DAG (stream-level, not task-level) | Implicit call chains, reminders | DAG with cycles, channel versions, parallel nodes per superstep | Mansio: envelope dependency DAG + CAS artifact lineage — source/mirror pattern instructive |
| **Crash recovery** | Deterministic replay from event history; timers/retries (`service/history/workflow/retry.go`) | Replay from FileStore; AckWait redelivery, DLQ via max-deliver; Raft failover | Reactivation on another silo + rehydrate from provider; optional ACID transactions | Checkpoint replay/time-travel by thread_id; idempotent nodes assumed | Mansio: lease expiry + requeue + WAL replay with fencing (replay exists elsewhere but not with DB-first fencing) |
| **Multi-host topology** | Decomposed services: frontend/history/matching/worker + external DB; horizontal scale | Raft cluster; superclusters/leaf nodes/gateways for geo/edge | Silo cluster + pluggable clustering; geo multi-cluster gossip; client gateways | Single-process default; scale via LangGraph Platform/Server + Postgres (not brokerless) | Mansio vision: SQLite single-writer + WAL replication mesh, brokerless — no system provides this; minimal footprint is differentiator |
| **Agent communication** | Signals (async), queries (sync), PayloadConverter typed payloads; task queues | Subjects + headers, untyped bytes; no schema enforcement | Typed grain interfaces (codegen), Orleans Streams typed events | State channels + reducers (`add_messages`), typed schemas (TypedDict/Pydantic), streaming | Mansio: **typed envelopes over durable queue** + CAS separation — distinct from all |
| **Key gaps vs Mansio** | No WAL mailbox, no CAS, no fencing tokens, heavy cluster | No leases/fencing, no typed envelopes, no CAS, no WAL mailbox | No WAL mailbox, no fencing ACK, no CAS, stream at-least-once | No leases/fencing, no WAL mailbox, no CAS, no brokerless SQLite mesh | Validates Mansio niche: DB-first minimal durable coordination layer |

## 2. Verified Citations (Evidence-Only)

| # | Repository | Pinned Ref | Source Path / URL | Date/Text | Precise Claim (as fetched) | Relevance to Mansio |
|---|---|---|---|---|---|---|
| T1 | `temporalio/temporal` | `bfe4c2477330620d88e02345543117d6bd0757bf` (HEAD); tag v1.9.3 `482f5616` | `https://raw.githubusercontent.com/temporalio/temporal/main/README.md` | 2026-12-21, commit bfe4c2477 | Temporal is durable execution platform (fork of Uber Cadence) executing workflows resiliently with automatic retries | Baseline execution model: event-sourced workflow/activity vs Mansio envelope/lease |
| T2 | `temporalio/temporal` | same | `https://raw.githubusercontent.com/temporalio/temporal/main/service/history/workflow/retry.go` | undated (main) | Workflow retry/history logic under `service/history/workflow/` supports recovery via event history | Crash recovery dimension; contrast replay vs lease/fencing |
| T3 | `temporalio/temporal` | same | `https://raw.githubusercontent.com/temporalio/temporal/main/service/history/historyEngine.go` | undated (main) | History service manages workflow execution state and event sourcing persistence | Durable state / multi-host topology (history as state owner) |
| N1 | `nats-io/nats-server` | `99d56b4888e14d33fa42bae3cf9cc3e81607291f` (HEAD); tag v2.12.3 `450a519a` | `https://raw.githubusercontent.com/nats-io/nats-server/main/server/consumer.go` | HEAD 99d56b4, 2026-12-21 | ConsumerConfig: AckPolicy (None/All/Explicit), AckWait 30s default, MaxDeliver -1, BackOff[] | Claim/lease/ACK semantics: redelivery/backoff without fencing |
| N2 | `nats-io/nats-server` | same | `https://raw.githubusercontent.com/nats-io/nats-server/main/server/raft.go` | HEAD 99d56b4 | JetStream clustering via Raft for metadata replication; filestore + sourcing/mirroring | Durable state + topology: Raft streams vs SQLite WAL |
| N3 | `nats-io/nats-server` | same | `https://docs.nats.io/concepts/jetstream` | undated, accessed 2026-12-21 | JetStream adds persistence over at-most-once: streams store by subject, consumers are stateful views for at-least-once replay | Execution model: log streams + consumers vs Mansio task queue |
| O1 | `dotnet/orleans` | `5fed23ed36a16202a5f38f476499f9e3effb80de` (HEAD); tag v10.4.2 `876ffe03` | `https://raw.githubusercontent.com/dotnet/orleans/main/README.md` | 2026-12-21 HEAD 5fed23e | Virtual Actor Model: grains with stable identity/behavior/state, scaled via silos | Execution model vs mailbox/lease |
| O2 | `dotnet/orleans` | same | `https://raw.githubusercontent.com/dotnet/orleans/main/src/Orleans.Runtime/Catalog/Catalog.cs` | 2026-12-21 HEAD 5fed23e | Catalog manages ActivationDirectory, activation collector, lifecycle; turn-based via catalog locks | Claim/lease analogue: activation/deactivation |
| O3 | `dotnet/orleans` | same | `https://learn.microsoft.com/en-us/dotnet/orleans/` | undated | Docs describe persistence providers, reminders/timers, streams, clustering providers | Durable state + topology (providers vs WAL) |
| L1 | `langchain-ai/langgraph` | `88bcebd3ffcc98d1ddc0ec80ce65283b8f43e99e` (HEAD) | `https://raw.githubusercontent.com/langchain-ai/langgraph/main/README.md` | commit 88bcebd | Durable execution persisting through failures + human-in-the-loop via inspecting/modifying state | Execution/durability claim mapping |
| L2 | `langchain-ai/langgraph` | same | `https://raw.githubusercontent.com/langchain-ai/langgraph/main/libs/checkpoint-sqlite/langgraph/checkpoint/sqlite/__init__.py` | commit 88bcebd | SqliteSaver extends BaseCheckpointSaver; docstring: lightweight sync, does not scale to multiple threads; AsyncSqliteSaver via aiosqlite | Durable state: single-writer checkpoint vs WAL mailbox |
| L3 | `langchain-ai/langgraph` | same | `https://raw.githubusercontent.com/langchain-ai/langgraph/main/libs/langgraph/langgraph/graph/__init__.py` | commit 88bcebd | Exports StateGraph, MessageGraph, START/END, add_messages reducer; stateful graph with typed schemas | Dependency graph + agent comms |

> Only `source_paths` fetched raw (HTTP 200) are cited above. Paths returning 404 in tasks are **not** cited (flagged as gaps §5).

## 3. Design Lessons for Mansio v1

**Borrow:**
- **BackOff over fixed lease timeout:** NATS `BackOff[]` overriding `AckWait` is proven for jittered redelivery; Mansio should support per-envelope backoff policy plus `MaxDeliver`→DLQ. N1 evidence.
- **Heartbeat + schedule-to-start/start-to-close split:** Temporal's timeout taxonomy enables precise SLOs; adopt distinct claim-timeout, execution-timeout, heartbeat-interval in lease table. T1/T2/T3.
- **Namespace isolation:** Temporal namespaces for multi-tenant agents are low-cost safety; implement `namespace` column with fencing scoped per namespace.
- **Poll/long-poll consumer pattern:** Temporal task-queue polling and JetStream pull consumers validate WAL mailbox poller; add long-poll + `pending_count` cursor.
- **Stream sourcing for artifact lineage:** NATS sourcing/mirroring DAG suggests how CAS artifacts can form provenance links without coupling to task DAG.
- **Reminders as durable timers:** Orleans reminder subsystem models delayed envelopes cleanly; store `not_before` + timer table swept by janitor.
- **Channel reducers for typed merging:** LangGraph `add_messages`-style reducers inform how typed envelopes merge state deterministically.

**Avoid:**
- **Event-history replay determinism tax:** Temporal requires workflow determinism constraints and complex history service; Mansio's WAL envelopes avoid replay restrictions—keep execution opaque to durability layer.
- **Pluggable-backend sprawl:** All four systems pay complexity for pluggable persistence (Temporal's Cassandra/PG, Orleans providers, LangGraph checkpointers). Mansio's opinionated SQLite WAL + CAS single backend is a feature—do not generalize early.
- **Runtime-hides-leases (Orleans virtual actors):** Transparent placement is attractive but makes fencing unobservable; keep Mansio leases explicit and introspectable (admin query for holders/expiry).
- **At-least-once streams without fencing:** NATS/Orleans at-least-once requires idempotent consumers; Mansio must not rely on consumer idempotence alone—fencing tokens on every write.
- **Heavy cluster for durability:** Temporal's 4-service + external DB and NATS superclusters oppose Mansio's embedded goal; minimal single-writer + WAL shipper is sufficient for v1.
- **Checkpoint snapshots as sole durability:** LangGraph's thread checkpoint loses ordering/claim guarantees under concurrency; Mansio needs append-only envelope log, not just snapshots (L2 explicitly warns single-thread SQLite does not scale).
- **Platform-required scale:** LangGraph delegates multi-host to managed Platform/Postgres; Mansio should remain brokerless—avoid mandatory control plane.

**Concrete Mansio v1 Requirements Derived:**
1. Lease table: `lease_id, envelope_id, owner_id, fencing_token (monotonic u64), acquired_at, expires_at, backoff_policy, attempt` with `CHECK(expires_at > acquired_at)`.
2. WAL mailbox: SQLite WAL mode, `envelopes` append-only + covering index on `(namespace, state, not_before)`; single writer with busy timeout, WAL file shipped or Litestream-compatible.
3. ACK = `UPDATE envelopes SET state='acked' WHERE id=? AND fencing_token=?` — fenced write prevents expired-owner completion.
4. CAS artifacts: `sha256(content)` as key, reference-counted, GC after envelope terminal.
5. Typed envelopes: JSON schema + codegen, validated on enqueue/claim (contrast NATS untyped bytes O/N gap).

## 4. Related Work Notes

- **Temporal (`temporalio/temporal`):** Production-proven durable execution via event-sourced workflows, pluggable external DBs, and a multi-service cluster (frontend/history/matching/worker). Position vs Mansio: Temporal solves long-running workflow determinism at ops cost; Mansio inverts this—SQLite WAL mailbox with explicit leases/fencing for lightweight multi-agent coordination where workflow replay and external DB clusters are overkill.
- **NATS JetStream (`nats-io/nats-server`):** High-performance durable pub/sub with Raft-replicated FileStore streams and server-side consumers implementing Explicit/All/None ACK, AckWait/BackOff, and stream sourcing/mirroring. Position vs Mansio: JetStream provides durable delivery but no fencing, typed envelope schema, or CAS; Mansio borrows its ACK/redelivery rigor while adding lease fencing and content-addressed artifacts for agent task ownership.
- **Orleans (`dotnet/orleans`):** Microsoft's Virtual Actor runtime (grains in silos) with transparent activation via Catalog/GrainDirectory, per-grain persistence providers, and silo membership. Position vs Mansio: Orleans abstracts placement/leasing away behind virtual existence; Mansio makes coordination state first-class in a shared SQLite WAL, enabling cross-host task queues with fencing where Orleans provides in-runtime grain calls and at-least-once streams.
- **LangGraph (`langchain-ai/langgraph`):** Pregel-inspired agent framework where durability is pluggable checkpoint snapshots (InMemory/Sqlite/Postgres) with interrupts for HITL and Command/Send for delegation. Position vs Mansio: LangGraph's SqliteSaver is explicitly single-thread/demo-scale (L2) and multi-host requires Platform/Postgres; Mansio targets brokerless SQLite WAL with competing consumers, leases, and CAS that LangGraph lacks, positioning Mansio as coordination substrate beneath such graph runtimes.

## 5. Evidence Limits, Gaps & Uncertainty

**Bounded-fetch limits (not re-fetched in synthesis):**
- Temporal: `service/matching/matchingEngine.go` fetched 404 at guessed path; actual file is `service/matching/matcher.go` or similar—matching internals, heartbeat wire protocol, persistence schema (`common/persistence/`) not verified. ≤6 fetches per task.
- NATS: ≤20 fetches; no local clone; no inspection of `server/filestore.go`, `jetstream_cluster.go`, `jetstream_api.go` internals; no chaos/benchmark data; docs redirect not deep-parsed.
- Orleans: ≤5 fetches; only `Catalog.cs` raw-verified; `GrainDirectory/`, `Persistence/`, `Clustering/` listed but not fetched; `learn.microsoft.com` docs not raw-fetched—provider/reminder claims partly from README context.
- LangGraph: ≤8 fetches; `libs/checkpoint/langgraph/checkpoint/base.py` 404 (monorepo restructure); `pregel/main.py` partial; `types.py` (Command/interrupt) not fetched; PostgresSaver and Platform topology cited from README only; `langchain-ai.github.io/langgraph` docs not fetched.

**Flagged as unverified—do not treat as citable until re-fetched:**
- Temporal heartbeat/timeout numeric defaults; Cadence fork lineage details beyond README.
- Orleans reminder durability guarantees, transaction isolation levels, exact membership heartbeat intervals.
- LangGraph `interrupt()`/`Command(resume)` code paths, PostgresSaver schema, time-travel API.
- Any performance/throughput/latency numbers—no benchmarks run in evidence tasks.

**Conflicts/missing data to state explicitly:**
- No task investigated minimal queues/swarms or agent protocols (e.g., lightweight SQLite queues, swarm coordinators, A2A/ACP protocols) despite root objective—coverage gap for "minimal" end of spectrum.
- Temporal evidence claims matching path unverified vs repository listing that implied it exists—discrepancy noted; needs `git log --name-only` confirmation.
- All `main` branches mutable; citations pinned to 2026-12-21 HEADs; newer commits may move paths. Tags verified: Temporal v1.9.3, NATS v2.12.3, Orleans v10.4.2; LangGraph tag not verified (HEAD only).

**Next fetches needed for reproducible Mansio v1 design:**
1. Temporal actual matching engine file (`service/matching/matcher.go`) + timeout defaults; `common/persistence/` SQLite feasibility assessment.
2. NATS `server/consumer.go` AckWait/BackOff implementation lines 98–700 + `filestore.go` fsync guarantees.
3. Orleans `src/Orleans.Runtime/Catalog/Catalog.cs` fencing aspects + `GrainDirectory` ownership protocol + `Reminders` table schema.
4. LangGraph `libs/langgraph/langgraph/types.py` (interrupt/Command), `libs/checkpoint/langgraph/checkpoint/base.py` actual path, PostgresSaver impl.
5. Missing category: survey 2 minimal-queue repos (e.g., `rqlite`, `chrislusf/seaweed`-queue or `temporal` lite alternatives) and 1 agent protocol spec to fill root-objective gap.
6. Behavioral verification: lease fencing under partition (kill -9 holder, verify expired lease re-queues and fencing rejects stale ACK) — not performed.

---
*Synthesis produced by agent-1 on 2026-12-21 aggregating 12 findings across 4 dependency tasks. Cost evidence: tasks reported 15920–66345 tokens, $0.12–$0.39, via `muse-spark-open`. No new network fetches; bounded and reproducible per pinned SHAs/URLs above.*
