# Mansio v1 Background Literature and Open-Source Architecture Review

**Access date:** 2026-12-21  
**Scope:** Bounded 4-literature + 1-synthesis topology; worker-chosen repos within harness-prescribed areas.  
**Evidence base:** 4 acked dependency artifacts (temporal-durable-execution, nats-jetstream-broker, ray-distributed-actors, langgraph-agent-workflows). No new sources fetched; all citations inherited from dependencies.

## 1. Root Objective

Conduct bounded, evidence-based background literature and open-source architecture review for Mansio v1, a database-first durable multi-agent coordination layer (SQLite WAL mailbox, leases/fencing/ACK, typed envelopes, CAS artifacts). Survey durable execution/workflow engines, message brokers with durable streams/queues, distributed actor systems, multi-agent/agent-workflow frameworks, and minimal queues/swarms or agent protocols. Identify 4 high-value GitHub repositories, verify canonical names/commits/paths/URLs, compare across 10 dimensions, and synthesize design lessons, Related Work notes, and explicit evidence limits.

## 2. Systems Studied

| # | Repository | Commit verified | Area |
|---|---|---|---|
| 1 | `temporalio/temporal` (server) + `temporalio/sdk-go` | `bfe4c2477330620d88e02345543117d6bd0757bf` / `b0f5397c4158c6609926c4fabaabd87b3db82fe0` | Durable execution/workflow engine |
| 2 | `nats-io/nats-server` (JetStream) | `99d56b4888e14d33fa42bae3cf9cc3e81607291f` (2026-12-18, tag v2.15.4) | Message broker with durable streams |
| 3 | `ray-project/ray` (Core) | `70b5dda35d9703e05a3db443ba9b9e04470fcc63` | Distributed actor system |
| 4 | `langchain-ai/langgraph` | `88bcebd3ffcc98d1ddc0ec80ce65283b8f43e99e` | Multi-agent/agent-workflow framework |

All commits verified via `git ls-remote` on 2026-12-21 per dependency evidence.

## 3. Comparison Matrix

| Dimension | Temporal (server+sdk-go) | NATS JetStream (nats-server) | Ray Core | LangGraph | Mansio v1 target |
|---|---|---|---|---|---|
| **Execution model** | Deterministic workflow + activity split; replay on append-only history; History/Matching/Frontend services orchestrate | Pub/sub with persistent streams; publishers append to subjects, consumers pull/push durable subscriptions; no workflow engine | Tasks (stateless) + Actors (stateful workers); Raylet/GCS resource-aware scheduling; ObjectRefs | Pregel/BSP graph: StateGraph nodes in supersteps via Pregel engine; conditional edges | DB-first mailbox-driven task coordination; typed envelopes dispatched via SQLite WAL |
| **Durable state** | Event-sourced history to pluggable stores (Cassandra/MySQL/Postgres via `common/persistence`); not SQLite WAL | FileStore (file blocks+index, `server/filestore.go`) + MemStore (`server/memstore.go`); mirrors/sources replication | GCS metadata (historically Redis, now in-memory + optional external); lineage for reconstruction; Plasma object store ephemeral; no system WAL | Pluggable checkpointers per thread_id (InMemory/Sqlite/Postgres) after each superstep; not durable execution guarantee | SQLite WAL mailbox + CAS artifact store; single-file durability |
| **Claim/lease/ACK/fencing** | Matching dispatches with timeouts/heartbeats; ACK via completion/failure; shard ownership via History; no fencing token | Consumer ACK (AckNone/AckAll/AckExplicit), AckWait timeout, Nak/Term, redelivery, work-queue via queue groups; no lease/fencing epochs | Ownership model: creator owns actor; failure via heartbeats/GCS; at-most-once actor tasks; no lease/fencing tokens | No distributed lease/fencing; interrupt() pause + checkpoint replay resume; no mailbox ACK | Leases with epoch fencing tokens + explicit ACK (gap in all 4) |
| **Agent membership** | SDK workers register workflows/activities to task queues/namespaces | Raft cluster (RaftNode/meta group/stream groups, `server/jetstream_cluster.go`); supercluster/gateway; leaf nodes | GCS tracks nodes/workers via heartbeats; autoscaler adds/removes; no lease expiry | Static graph nodes; no dynamic registry | Dynamic swarm join with lease-expiry membership (none provide) |
| **Dynamic delegation** | Child workflows, continue-as-new, signals/queries (workflow code) | Consumers add/remove dynamically; routing via subjects/wildcards; no typed delegation | Nested tasks, actor creation, handle passing, placement groups | Command/Send primitives, subgraphs, interrupt for human handoff | Agent-to-agent typed delegation with envelope handoff |
| **Dependency graph** | Implicit in workflow code (activities/child workflows) | Sequence/partitioning; mirrors/sources simple dependencies; no DAG | DAG via ObjectRefs with lineage scheduler; not persistent workflow DAG | Explicit StateGraph edges + conditional edges | Explicit DAG mailbox with dependency-aware scheduling |
| **Crash recovery** | Replay from immutable history on any worker | Filestore replay + Raft log replication/leader election | Lineage reconstruction; actor restart via max_restarts; GCS HA needs external Redis/K8s operator | Checkpoint reload via same thread_id; single-process only | WAL replay + lease expiry + fencing (none fully provide) |
| **Multi-host topology** | Horizontally sharded cluster (Frontend/History/Matching); workers scale independently | Cluster (Raft streams), supercluster/gateway geo-federation, leaf edge | Head (GCS/scheduler) + workers (Raylets) + per-node Plasma; gRPC; 1000s nodes | Single-process default; multi-host via managed LangGraph Platform (closed) | Embedded-first, multi-host via SQLite WAL coordination (lighter than Temporal/Ray) |
| **Agent communication** | Signals, queries, Nexus RPC; typed payloads via DataConverter | Subject pub/sub + req/reply + push/pull consumers; untyped JSON/binary | Plasma zero-copy + gRPC control; actor method calls via Raylet forwarding | State channels + messages channel shared across nodes | Typed envelopes with schema enforcement + CAS artifact refs |
| **Gaps vs Mansio** | No SQLite WAL mailbox; no CAS artifacts; no lightweight fencing; workflow-centric, heavy (needs DB cluster); envelopes not first-class | No leases/fencing/epochs; no CAS/SQLite WAL; no typed envelopes; no workflow DAG scheduler; work-queue lacks transactional fencing | No WAL mailbox; no fencing/leases; no CAS durability; GCS not durably persisted; no typed ACK protocol | No WAL mailbox/leases/fencing/CAS; checkpointer ≠ durable execution; no membership discovery; single-process durability; Platform closed | — |

## 4. Verified Citations

Only citations present in supplied evidence are used. No new URLs/commits/paths invented.

| # | URL (verified) | Date/commit | Precise claim | Relevance to Mansio |
|---|---|---|---|---|
| T1 | https://raw.githubusercontent.com/temporalio/temporal/main/README.md | HEAD `bfe4c2477330620d88e02345543117d6bd0757bf` | Server executes Workflows resiliently, handling failures/retries; fork of Uber Cadence | Execution model baseline: server-managed durability vs DB-first mailbox |
| T2 | https://raw.githubusercontent.com/temporalio/temporal/main/docs/architecture/README.md | HEAD `bfe4c2477330620d88e02345543117d6bd0757bf` | Append-only history per workflow execution; replay recreates state; services Frontend/History/Matching/Internal Workers | Durable state via event log + replay; claim via Matching task queues; contrasts SQLite WAL+fencing |
| T3 | https://raw.githubusercontent.com/temporalio/sdk-go/main/worker/worker.go | HEAD `b0f5397c4158c6609926c4fabaabd87b3db82fe0` | Worker hosts workflow/activity impls; Start/Run/Stop lifecycle; Registry; polls server | Membership = task-queue registration; delegation via child workflows; no CAS/typed envelopes |
| N1 | https://raw.githubusercontent.com/nats-io/nats-server/99d56b4888e14d33fa42bae3cf9cc3e81607291f/server/jetstream_api.go | 2026-12-18 `99d56b4888e14d33fa42bae3cf9cc3e81607291f` | StreamConfig/ConsumerConfig define durable stream storage, retention, ack policies | Durable state baseline: FileStore vs SQLite WAL mailbox |
| N2 | https://raw.githubusercontent.com/nats-io/nats-server/99d56b4888e14d33fa42bae3cf9cc3e81607291f/server/filestore.go | 2026-12-18 `99d56b4888e14d33fa42bae3cf9cc3e81607291f` | FileStoreConfig + file-backed message blocks; MemStore in `server/memstore.go` is in-memory alt | File WAL vs relational mailbox; crash recovery via replay |
| N3 | https://raw.githubusercontent.com/nats-io/nats-server/99d56b4888e14d33fa42bae3cf9cc3e81607291f/server/consumer.go | 2026-12-18 `99d56b4888e14d33fa42bae3cf9cc3e81607291f` | AckPolicy (AckNone/AckAll/AckExplicit), AckWait, NumRedelivered, work-queue/push-pull, redelivery on timeout/Nak/Term | Claim/lease/ACK analog without fencing tokens |
| R1 | https://raw.githubusercontent.com/ray-project/ray/master/python/ray/actor.py | `70b5dda35d9703e05a3db443ba9b9e04470fcc63` (2026-12-21) | Actors as stateful workers via ActorClass; handles as object refs; owner lifecycle | Execution model vs typed mailbox/lease |
| R2 | https://raw.githubusercontent.com/ray-project/ray/master/src/ray/gcs/gcs_server/gcs_actor_manager.h | `70b5dda35d9703e05a3db443ba9b9e04470fcc63` | GCS tracks actor state (creation/scheduling/death), notifies owners | Durable state + membership: GCS vs SQLite WAL + leases |
| R3 | https://docs.ray.io/en/latest/ray-core/actors.html | Ray 2.61.0 docs snapshot | Actors as stateful workers with resource declaration, handle passing, generator/cancellation, object store integration | Communication + dynamic delegation via nested tasks/actor creation |
| L1 | https://raw.githubusercontent.com/langchain-ai/langgraph/88bcebd3ffcc98d1ddc0ec80ce65283b8f43e99e/libs/langgraph/langgraph/graph/state.py | `88bcebd3ffcc98d1ddc0ec80ce65283b8f43e99e` HEAD 2026-12-21 | StateGraph with nodes/edges/typed state channels | Execution model: Pregel graph vs mailbox coordination |
| L2 | https://raw.githubusercontent.com/langchain-ai/langgraph/88bcebd3ffcc98d1ddc0ec80ce65283b8f43e99e/libs/langgraph/langgraph/pregel/main.py | `88bcebd3ffcc98d1ddc0ec80ce65283b8f43e99e` | Pregel class orchestrates graph supersteps | Durable execution + crash recovery via checkpoint resume |
| L3 | https://github.com/langchain-ai/langgraph | HEAD `88bcebd3ffcc98d1ddc0ec80ce65283b8f43e99e` via `git ls-remote` | Repo exists; HEAD + tags v0.0.x/sdk 0.4.x verified | Canonical repo verification |

Additional verified paths (no direct citation fetch but listed in evidence): `service/history/historyEngine.go`, `common/persistence/dataStoreFactory.go` (Temporal); `server/memstore.go`, `server/jetstream_cluster.go` (NATS); `src/ray/core_worker/core_worker.h`, `dashboard/dashboard.py` (Ray); `libs/langgraph/langgraph/pregel/__init__.py` (LangGraph).

## 5. Design Lessons for Mansio v1

**SQLite WAL mailbox:** JetStream FileStore block pattern informs WAL segment design—add SQLite transactions + checksums + explicit fencing. Temporal's history immutability lesson: make mailbox history append-only, replay-reconstructible. Ray's Plasma shows value of zero-copy data plane but warns: keep durability separate (CAS, not ephemeral object store). LangGraph's per-thread checkpoint pattern is useful for resume; Mansio should generalize to per-agent mailbox with thread-like isolation.

**Leases/fencing/ACK:** Adopt Temporal timeout/heartbeat claim + sharding-aware matching, but with lightweight SQLite leases (no external DB cluster). Adopt JetStream AckWait + redelivery + dead-letter—augment with fencing epoch tokens so stale workers cannot commit. Ray's ownership/heartbeat is insufficient (soft liveness, no epochs); Mansio must enforce fencing at the DB layer. LangGraph interrupt/resume shows need for durable pause but lacks distributed safety—Mansio needs WAL + fencing around resume.

**Typed envelopes:** Temporal DataConverter/payloads and NATS untyped pub/sub both lack Mansio's typed envelopes with CAS artifact refs; enforce schema at mailbox ingress, store artifacts content-addressed, reference by hash in envelope (none of the 4 provide this).

**CAS artifacts:** No system surveyed provides CAS artifacts with durability semantics. Temporal payloads, JetStream file blocks, Ray Plasma, and LangGraph state channels are all either ephemeral or not content-addressed. Mansio opportunity: first-class CAS with GC tied to mailbox ACK.

**Operational weight:** Temporal requires Cassandra/Postgres/MySQL cluster; Ray needs head node + GCS HA (Redis/K8s operator); JetStream needs Raft clustering; LangGraph multi-host needs closed Platform. Mansio's SQLite WAL single-file mailbox is differentiated—target single-node durability with optional multi-host via Raft meta-group pattern borrowed from JetStream `jetstream_cluster.go`.

## 6. Related Work Notes

**Temporal (temporalio/temporal @ bfe4c2477, temporalio/sdk-go @ b0f5397c):** Durable execution via event-sourced workflow histories in pluggable backends, replay-based recovery, and server-side task queues with lease/timeout claims via Matching service. SDK workers poll and ACK via completion reports. Strengths: proven sharding, deterministic replay caveat for LLM agents, timeout/heartbeat claim pattern reusable. Gaps vs Mansio: no embedded SQLite WAL mailbox, no CAS artifacts, no explicit agent fencing, heavier operability, agent-to-agent typed envelope + ACK not first-class. Sources: T1–T3.

**NATS JetStream (nats-io/nats-server @ 99d56b4, v2.15.4):** Broker-centric durable pub/sub with file-backed streams (FileStore/MemStore), explicit consumer ACK/redelivery, work-queue semantics, and Raft-based clustering (meta/stream groups, supercluster). Excels at high-throughput durable messaging and topology. Design input: AckWait/redelivery/dead-letter and block-store pattern. Gaps: no leases/fencing/epochs, no CAS/SQLite WAL mailbox, no typed envelopes or workflow DAG scheduler, work-queue lacks transactional fencing token. Sources: N1–N3.

**Ray Core (ray-project/ray @ 70b5dda):** Distributed actors as stateful workers managed by GCS with ownership-based failure detection, Plasma object store data plane, and lineage-based reconstruction. Dynamic delegation via nested tasks/actor handles. Strengths: resource-aware scheduling, scale to 1000s nodes, placement groups. Gaps: memory-first, best-effort reconstruction; GCS not durably persisted by default (HA needs external Redis/K8s operator); no WAL mailbox, no fencing/leases, no CAS artifacts, no typed envelope ACK. Sources: R1–R3.

**LangGraph (langchain-ai/langgraph @ 88bcebd):** Pregel/BSP graph engine where StateGraph nodes execute in supersteps; durable state via pluggable checkpointers (Memory/Sqlite/Postgres) per thread_id with interrupt/resume via checkpoint replay; dynamic delegation via Command/Send/subgraphs. Single-process by default; multi-host via managed Platform. Lesson: checkpoint-per-thread resume pattern. Gaps: no distributed leases/fencing/ACK, no WAL mailbox, no CAS, no typed-envelope mailbox, no membership discovery, no open-source distributed scheduler. Sources: L1–L3.

## 7. Evidence Limits, Gaps, and Open Questions

**Evidence limits (inherited from dependencies):**
- Temporal: <20 fetches; persistence schema details and exact lease timeout values not verified; no load test; `common/persistence/README.md` 404 (path moved); server tags to v1.9.3 / sdk-go to v1.53 observed but not verified.
- NATS: bounded to 4 file fetches + ls-remote; no load/soak tests; docs via raw GitHub, not docs site.
- Ray: no full clone/build/compile verification; headers only via raw.githubusercontent.com; GCS HA details vary by deployment (internal/Redis/K8s operator) not fully fetched; Ray Serve/Workflows not deep-dived (Core actors only); `dashboard/dashboard.py` fetch truncated.
- LangGraph: Platform server code not verified (closed/managed); `libs/checkpoint/.../sqlite/__init__.py` 404 in current layout (now `langgraph-checkpoint-sqlite` separate package); SQLite WAL mode not confirmed; multi-host topology inferred from docs not code.

**Unverified/missing evidence (explicit):**
- No independent re-fetch of primary sources in this synthesis; all claims rely on dependency artifacts. New URLs/commits/paths would be fabrication—none introduced.
- No minimal queues/swarms or agent protocols (e.g., A2A/MCP) deep-dived—bounded topology covered 4 literature tasks only; "minimal queues/swarms or agent protocols" area not separately assigned. This is a coverage gap vs root objective's 5th bullet.
- No quantitative performance, latency, or throughput data; no failure-injection tests.
- No verification of Mansio's own SQLite WAL implementation (review is prospective).

**Open questions for Mansio v1:**
1. Lease duration / AckWait / fencing epoch granularity: adopt JetStream-style AckWait + Temporal heartbeat, but values need workload-specific tuning and fencing token scope (per-mailbox vs per-task).
2. WAL segment sizing, checkpointing, and GC interaction with CAS artifacts—FileStore block pattern needs adaptation to SQLite WAL truncation.
3. Multi-host: embedded Raft for meta group (JetStream pattern) vs SQLite WAL with external coordinator—HA durability tradeoff unresolved.
4. Typed envelope schema evolution and DataConverter-like versioning—compatibility matrix (Temporal SDK/server lesson) needed.
5. Swarm membership discovery and dynamic delegation protocol—no surveyed system provides Mansio's target; new design required.
6. LangGraph interrupt/HITL pattern: how to add durable human approval with fencing in Mansio mailbox.

---
*This synthesis aggregates only citations present in supplied evidence; no sources, commits, paths, or dates were invented. All repository names, commits, and paths were verified by dependency workers via Bash curl/git on 2026-12-21.*
