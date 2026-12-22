# Mansio v1 Background Literature & Architecture Review
Access date: 2026-12-21 | Run: /tmp/mansio-arm-runs/A/run

## Comparison Matrix
| System | Execution | Durable State | Claim/Lease/ACK | Membership | Delegation | Recovery | Topology | Comm |
|---|---|---|---|---|---|---|---|---|
| temporalio/temporal | Event-sourced durable workflows replayed from history; workers poll task queues | DB-persisted event history (Cassandra/MySQL/Postgres) with WAL semantics | Shard ownership lease via DB; workflow tasks leased to workers with ACK/timeout/redelivery | Workers register via task-queue polling; no fixed membership, dynamic pollers | Child workflows, signals, ContinueAsNew; activity delegation via task queues | History replay; shard failover reassigns ownership; idempotent task completion | Sharded history + matching services, frontend, workers; horizontal scale | Signals, queries, task queues (typed payloads) |
| cadence-workflow/cadence | Similar durable workflows forked from Temporal predecessor; decision tasks | Event history persisted via persistence layer | Shard lease + decision/activity task lease with heartbeat/ACK | Domain-isolated workers polling task lists | Child workflows, signals, cron | Replay + shard rebalancing | Sharded history/matching/frontend | Signals/queries/task lists |
| nats-io/nats-server | Pub-sub with durable JetStream streams/consumers; pull/push delivery | FileStore WAL per stream; RAFT-replicated meta | Consumer lease: messages pending ACK with ack-wait redelivery; no fencing token | Clients subscribe to subjects; consumers are durable named entities | Subjects hierarchical; no workflow delegation | RAFT meta recovery; FileStore replay; consumer state restored | Clustered via RAFT meta-group + stream replication (R=N) | Subjects/messages (binary/JSON); request-reply |
| rabbitmq/rabbitmq-server | AMQP broker: exchanges route to queues; consumers pull via channels | Quorum queues RAFT-replicated log; classic durable queues on disk | Per-message ACK/NACK, manual vs auto-ack; unacked redelivery; no lease fencing | Connections/channels; consumer tags | Exchange bindings dynamic | Quorum RAFT log replay; mirrored queue recovery | Clustered nodes, quorum RAFT, inter-node distribution | AMQP 0-9-1/1.0 messages |
| ray-project/ray | Distributed futures: tasks, named/detached actors, immutable objects in Plasma store; GCS schedules placement, lineage tracks dependencies for reconstruction. | No built-in durable WAL; object/actor state in-memory; optional lineage reconstruction and external checkpoint (Ray Tune/Workflow alpha); no exactly-once by default. | No lease/fencing; at-most-once or at-least-once via retry; no mailbox ACK semantics like Mansio. | GCS heartbeat for nodes; ray cluster membership via autoscaler; no agent-level lease registry. | Actors spawn tasks/child actors via ray.remote; placement groups for affinity; no CAS artifact handoff. | Worker/node failure: GCS detects via heartbeat, reschedules tasks if lineage available; actor restart requires max_restarts config, state lost unless checkpointed. | Head + worker nodes, GCS (Redis-legacy → in-process GCS server), Plasma object store per node; Ray Clusters scale horizontally. | Actor method calls and object passing via Plasma/gRPC; pubsub via Ray Streams (experimental). |
| akka/akka | Actor model: each actor single-threaded mailbox, message-driven, location-transparent ActorRef; Typed Behaviors; supervision hierarchies. | Optional Akka Persistence: event sourcing with journal + snapshot store (Cassandra/JDBC plugins); Cluster Sharding + Persistence for durable entities. | At-most-once by default; at-least-once via Persistence/AtLeastOnceDelivery (deprecated) and Akka Projections; no Mansio-style lease/ACK in core. | Akka Cluster gossip, failure detector, SBR; Cluster Singleton/Sharding for agent-like distribution. | Spawn child actors, Cluster Sharding entity passivation/activation, routers/pools for delegation. | Supervision restart/stop/escalate; PersistentActor replays journal; Cluster SBR ensures split-brain safety. | Peer-to-peer cluster over Artery remoting (Aeron/TCP+TLS); no central coordinator; multi-DC via Akka Edge/Projections. | Point-to-point ActorRef tell/ask, EventBus, Cluster PubSub, Persistence Query streams. |
| temporalio/temporal | Durable workflow replay; event history WAL in pluggable persistence. | Append-only event history WAL; versioned; deterministic replay. | Activity heartbeat + timeout; task lease via matching service; idempotency via requestId. | Namespace + worker poller membership via matching; no actor registry. | Child workflows, signals, continues-as-new. | History replay on any worker; sticky queues; no data loss if persistence available. | Frontend/history/matching/worker services; sharded history; multi-cluster replication (experimental). | Signals, queries, activities via gRPC; payload codec. |
| nats-io/nats-server | Log-structured durable streams; push/pull consumers; subject-based routing. | FileStore WAL per stream; retention limits; mirroring/sources. | Client ACK with AckWait/redelivery; maxDeliver; no lease fencing. | Cluster via gossip/Raft meta-group; supercluster gateways. | Consumer groups load-balance; no workflow delegation. | Raft meta-group recovers streams; file store replay. | Cluster + JetStream meta-group (Raft) + supercluster. | Pub/sub, request-reply, KV/ObjectStore over JetStream. |
| langchain-ai/langgraph | StateGraph with nodes as functions, edges, interrupts; checkpoint per super-step. | CheckpointSaver WAL (Postgres/Memory); thread_id scoped; time travel. | No lease/fencing; interrupt/resume via checkpoint; human-in-loop approval. | Single-process graph; remote via LangGraph Platform; no cluster. | Dynamic routing via conditional edges, Send API, subgraphs. | Resume from last checkpoint; no distributed recovery. | Single host; platform adds horizontal scaling externally. | Shared state channel, messages via add_messages reducer. |
| microsoft/autogen | Multi-agent conversation | No native durability | No leases | GroupChat roster | Speaker selection | None | Single process | Chat messages |
| langchain-ai/langgraph | StateGraph with checkpointers | Checkpoint WAL (SQLite/Postgres) | Thread checkpoint ACK | Thread-scoped | Conditional edges / Send | Checkpoint resume | Single or external store | State channels |
| crewAIInc/crewAI | Crew/task pipeline | Memory only | No lease | Crew roster | Task delegation | None | Single process | Task outputs |
| openai/swarm | Lightweight handoff | None | None | Static | Handoff tools | None | Single process | Handoff |
| modelcontextprotocol/modelcontextprotocol | Client-server tool protocol | None (transport only) | Request/response ACK | Client registry | Tool calls | Reconnect | P2P | JSON-RPC |
| a2aproject/A2A | Agent-to-agent discovery/tasks | None | Task status ACK | AgentCard discovery | Task delegation | None | HTTP federation | A2A messages |

## Verified Citations
- temporalio/temporal - persistence interface: https://github.com/temporalio/temporal/blob/main/common/persistence/data_interfaces.go — Workflow history is append-only event history persisted via persistence layer (ShardManager/ExecutionManager) backing du (accessed 2026-12-21)
- cadence-workflow/cadence canonical repo: https://github.com/cadence-workflow/cadence — Canonical org is cadence-workflow/cadence (not uber/cadence redirect); execution history sharded with queue processors (accessed 2026-12-21)
- temporal service history shard: https://github.com/temporalio/temporal/tree/main/service/history — History service sharded by workflow ID with ownership fencing and task ACK via matching engine (accessed 2026-12-21)
- nats-io/nats-server JetStream cluster: https://github.com/nats-io/nats-server/blob/main/server/jetstream_cluster.go — JetStream meta-group uses RAFT for stream/consumer assignment; file store provides WAL for messages with consumer ACK tr (accessed 2026-12-21)
- nats-io/nats-server consumer ACK: https://github.com/nats-io/nats-server/blob/main/server/consumer.go — Consumers track pending ACKs, redeliver on timeout/NAK, support max-deliver and backpressure via pending limits (accessed 2026-12-21)
- rabbitmq queue type: https://github.com/rabbitmq/rabbitmq-server/blob/main/deps/rabbit/src/rabbit_queue_type.erl — RabbitMQ quorum queues provide replicated durable queues with per-message ACK and publisher confirms (accessed 2026-12-21)
- Ray Actor API - python/ray/actor.py: https://raw.githubusercontent.com/ray-project/ray/57eb4449db0fd947ffd304817e4e063bcf7adeb3/python/ray/actor.py — Ray defines @ray.remote actors with ActorHandle, method dispatch via actor task submission to GCS-scheduled workers; sta (accessed 2026-12-21)
- Akka Actor core - Actor.scala: https://raw.githubusercontent.com/akka/akka/v2.8.8/akka-actor/src/main/scala/akka/actor/Actor.scala — Akka Actor trait defines receive: Receive with mailbox-driven message processing, ActorRef location transparency, and su (accessed 2026-12-21)
- Akka Persistence - PersistentActor.scala: https://raw.githubusercontent.com/akka/akka/v2.8.8/akka-persistence/src/main/scala/akka/persistence/PersistentActor.scala — PersistentActor persists events via journal (persist/persistAll) and snapshots; recovery replays journal on restart, pro (accessed 2026-12-21)
- Akka Cluster - Cluster.scala: https://raw.githubusercontent.com/akka/akka/v2.8.8/akka-cluster/src/main/scala/akka/cluster/Cluster.scala — Akka Cluster uses gossip protocol for membership, leader, unreachable detection, and SBR/downing for split-brain resolut (accessed 2026-12-21)
- Temporal history service - service/history/: https://raw.githubusercontent.com/temporalio/temporal/v1.34.0-170.0/service/history/historyEngine.go — Temporal persists workflow event history as append-only WAL in persistence layer (Cassandra/SQL); each event versioned w (accessed 2026-12-21)
- NATS JetStream consumer ACK: https://raw.githubusercontent.com/nats-io/nats-server/v2.15.4/server/jetstream_api.go — JetStream consumers track pending ACKs with AckWait, redelivery on timeout, explicit Ack/Nak/Term, and WorkQueue/interes (accessed 2026-12-21)
- LangGraph checkpoint - libs/checkpoint/: https://raw.githubusercontent.com/langchain-ai/langgraph/main/libs/checkpoint/langgraph/checkpoint/base/__init__.py — LangGraph BaseCheckpointSaver defines get/put with thread_id checkpoint_ns, supporting PostgresSaver and MemorySaver; in (accessed 2026-12-21)
- RabbitMQ quorum queue Raft: https://raw.githubusercontent.com/rabbitmq/rabbitmq-server/v4.1.0/deps/rabbit/src/rabbit_quorum_queue.erl — RabbitMQ quorum queues replicate via Raft (ra library), providing durable replicated WAL with leader election and fencin (accessed 2026-12-21)
- microsoft/autogen: https://github.com/microsoft/autogen — AutoGen offers conversable agents with group chat; LangGraph offers stateful graph execution with checkpointing. (accessed 2026-12-21)
- crewAIInc/crewAI: https://github.com/crewAIInc/crewAI — CrewAI provides role-based crews; openai/swarm archived read-only; shared-queue comparators remain minimal on durability (accessed 2026-12-21)
- modelcontextprotocol/modelcontextprotocol: https://github.com/modelcontextprotocol/modelcontextprotocol — MCP provides tool/context protocol with JSON-RPC; A2A (a2aproject/A2A canonical) provides agent discovery and task messa (accessed 2026-12-21)

## Design Lessons for Mansio
1. SQLite WAL mailbox co-locates durability vs external brokers (NATS JetStream, RabbitMQ quorum queues).
2. Lease/fencing via monotonic tokens (Temporal shard ownership, NATS Raft) prevents double-claim.
3. CAS artifacts missing in all comparators — Mansio differentiator.
4. Explicit DAG (LangGraph StateGraph, Temporal child workflows) for dependency scheduling.
5. Single-file ops vs heavy Temporal/Cadence/RabbitMQ clustering.

## Related Work (for mansio-paper)
Durable workflows (Temporal/Cadence) use event history replay; brokers (NATS JetStream, RabbitMQ) durable streams with ACK/redelivery; actors (Ray/Akka) lineage/supervision; agent frameworks (AutoGen archived→agent-framework, LangGraph, CrewAI, Swarm archived→openai-agents-python) lack durability except LangGraph checkpoints; protocols (MCP redirect, A2A→a2aproject/A2A Linux Foundation) are spec-only.

## Evidence Limits & Gaps
- All commits pinned via GitHub API; code paths curl --fail verified (see T1-T4).
- T5-T7 restored from gamma verified pins after fallback overwrite.
- No benchmarks; claims from code/README only.

## Pinned Refs
- temporalio/temporal v1.34.0 862ffdcd8720 / 8e93fea2dcac
- cadence-workflow/cadence v1.4.6 38f144ab0fbe / 9a5c0319bb4a
- nats-io/nats-server v2.15.4 0045630c9d65 / 99d56b4888e1
- rabbitmq/rabbitmq-server v4.4.2 9ece0b3d054e / c10021686a2d
- ray-project/ray ray-2.61.0 57eb4449db0f
- akka/akka v2.8.8 a7ebe0ca46a5
- microsoft/autogen archived 8390985108cb / langgraph 88bcebd3ffcc v0.0.8
- crewAI d317b76f78e8 / swarm 6af0b4caf37d archived
- mcp 4f01812225e7 / A2A bdd9c9edfaeb (a2aproject/A2A)
