# Background Literature and Open-Source Architecture Review for Mansio v1

**Access/audit date:** 2026-12-21 (UTC)  
**Scope:** bounded, evidence-based background review of durable execution/workflow
systems, message brokers, distributed actor systems, multi-agent coordination
frameworks, minimalist shared-queue agent swarms, and agent protocols, with
comparisons to Mansio v1's database-first mailbox/lease/fence/envelope/CAS design.
This is **not** a claim of a complete survey, formal benchmark, or proof of
novelty. Every URL below was fetched during the live run or the post-run audit;
the audit verified HTTP 200 for the evidence URLs listed in worker artifacts and
resolved repository commit pins via GitHub API/`git ls-remote`. Some worker
claims were corrected after audit (notably Temporal code paths, CrewAI paths,
and branch-HEAD-vs-tag relationships); the raw worker artifacts and call logs
are preserved under `research/background/results/`.

**Provenance:** 3 Claude Code CLI headless workers (`worker-1`, `worker-2`,
`worker-3`) coordinated through Mansio v1 SQLite WAL `Mailbox`, typed `Envelope`
bodies, fenced claims/renewals/ACKs, atomic `ack_with_messages`, and `LocalCas`
artifacts. The objective worker autonomously decomposed the objective into 7
literature tasks plus a synthesis task. The synthesis worker produced the first
aggregated draft from dependency artifacts; the orchestrator/auditor then
performed citation-path and claim verification and edited this final review.
See `SELF_ORGANIZING_SWARM_REPORT.md` for orchestration truth labels, task IDs,
leases/fences/ACKs, costs, and failures.

## 1. High-Value Repository Comparison Matrix

Depth labels: **C** = source code/path inspected and verified at the pinned
commit; **D** = documentation/README inspected; **L** = limited/partial evidence
(gaps listed). "Branch HEAD" commits are the commits observed at run time and
verified to resolve; tags are listed separately when their target differs.

| Repository / evidence commit | Tag/ref (verified target) | Depth | Execution model | Durable state | Claim / lease / ACK | Membership / delegation / dependency graph | Crash recovery / topology / agent communication | Gaps |
|---|---|---|---|---|---|---|---|---|
| `temporalio/temporal` `8e93fea2dcac3b517f0bd1d3522f85d745e81b05` (main HEAD, 2026-12-21) | `v1.33.0` → `27a8c6b8ba594e23f2664f08d59dc4c5255c8c5b` | C/D | Event-sourced durable workflow execution; workers poll task queues | Workflow event history + visibility in pluggable stores; history shards | History shard ownership uses `RangeID` fencing; task-queue backlog managers; worker task completion (no shared agent mailbox) | Polling workers; shard ownership via Ringpop membership; delegation via child workflows/signals/Nexus; dependencies implicit in workflow history | History replay; shard failover/replication; multi-service cluster with external DB (Cassandra/MySQL/Postgres/SQLite mentioned in architecture doc) | No native CAS artifact store; no per-message agent lease/fencing mailbox; need external DB/visibility; exact activity-lease internals not audited here |
| `cadence-workflow/cadence` `9a5c0319bb4a8ecd3f41249820e39dc1f113d87c` (master HEAD, 2026-12-19) | `v1.4.6` → `38f144ab0fbea13b9e26d4267a67e6adef66e350` | C/D | Event-sourced workflow/decision-task engine forked by Temporal | Shard-partitioned workflow histories in Cassandra/MySQL/PostgreSQL; Elasticsearch visibility referenced in README | Shard ownership/failover paths (`service/history/shard/context.go`); tasklist dispatch; no cross-agent CAS lease | Domain/tasklist abstraction; workers poll; child workflows/signals; queue processors for timers/transfer/replication | Shard re-acquisition; replication/NDC paths; multi-service + external DB/Kafka/ES topology | Shard fencing and SDK claim details not fully code-verified; no typed agent envelopes/CAS artifacts; heavier operations than embedded SQLite |
| `nats-io/nats-server` `0045630c9d65e23d6173642b071d4c5d78d0de87` (annotated tag v2.15.4 peeled commit, 2026-12-15); main HEAD `99d56b4888e14d33fa42bae3cf9cc3e81607291f` also inspected | `v2.15.4` (annotated tag object `13a6ce7…`) | C/D | Broker with core NATS pub/sub and JetStream durable streams/consumers | FileStore-backed streams and server-side consumer state; Raft replication in clustered JetStream | `AckPolicy` (`AckNone`/`AckAll`/`AckExplicit`), `AckWait`, `MaxDeliver`, `MaxAckPending` redelivery/backpressure; timer-based, **not** monotonic fencing leases | Clients connect to brokers; Raft meta/stream groups; subjects/queue groups; stream source/mirror is log topology, not workflow DAG | FileStore/Raft replay; unacked redelivery; leaf/supercluster topologies; no durable workflow state machine | No fencing epoch on ack; no CAS artifact transaction; no typed agent envelope or workflow dependency graph; subject payloads are byte messages |
| `rabbitmq/rabbitmq-server` `9ece0b3d054e805f36f769de1b0412b94cdc7244` (tag v4.4.2 commit, 2026-12-08) | `v4.4.2` | D/L | AMQP broker with exchanges/bindings/queues; Streams for append logs | Durable queues/exchanges; quorum queues and Streams (README); queue metadata/message stores | Channel ACK/NACK, consumer prefetch/QoS, redelivery on disconnect/timeout; no lease fencing token | Erlang cluster membership; federation/shovel; routing keys; not workflow dependency graph | Queue replication/recovery; unacked requeue; clustered multi-host topology | Quorum-queue internals and exact source paths not audited in depth; no CAS artifact/lease fence; workflow DAG left to applications |
| `ray-project/ray` `57eb4449db0fd947ffd304817e4e063bcf7adeb3` (tag `ray-2.61.0` commit, 2026-11-30) | `ray-2.61.0` | C/D | Distributed tasks (stateless) + actors (stateful) + objects; GCS/raylet control plane referenced in docs/worker notes | In-memory control state/lineage; Plasma object store is ephemeral; no built-in durable user-state WAL | No mailbox lease/fencing/ACK; GCS scheduling/lineage replay | GCS/node heartbeats; placement groups; implicit object-dependency DAG; no user-defined CAS dependency graph | Lineage/object reconstruction and actor restart; head+workers topology (GCS head availability gap) | GCS source paths cited by worker were not found at pinned tag (architecture docs 404/moved); no typed durable mailbox; ephemeral object store; not a direct durable-coordination comparator |
| `akka/akka` `a7ebe0ca46a55d62270b959942e6698727e400aa` (tag v2.8.8 commit, 2024-10-28) | `v2.8.8` | C/D | Typed/classic actor model; per-actor mailbox, supervision | `akka-persistence` per-actor journal/snapshot event sourcing (not a shared mailbox DB) | At-least-once delivery / ACK patterns documented; cluster sharding uses coordination leases; no shared claim-lease fence token like Mansio | Cluster gossip/failure detector/split-brain resolver; sharding coordinator; child actors/forwarding; no workflow DAG | Let-it-crash supervision + persistence replay; peer-to-peer seed/gossip cluster; typed ActorRef messaging | Business Source License 1.1 (verified `LICENSE`); per-actor persistence is not shared queue/CAS; no built-in durable multi-agent delegation graph |
| `microsoft/autogen` `8390985108cb1e3881f5f7297765758d8ad2540c` (main HEAD, 2026-11-12) | `v0.4.4` → `bd5a24ba72ba01c4ec7509f027caaa7454b5f6d0` | C/D | In-memory async AgentChat/GroupChat; termination conditions route conversation | Conversation history in memory; no WAL/checkpoint guarantees | No lease/fencing/ACK mailbox; direct in-process team dispatch | Static team construction; LLM/selector handoffs; conversation graph not workflow DAG | No durable replay; single-process async topology; broadcast message list | README states archived and successor Microsoft Agent Framework; no typed durable envelope/CAS; path reorganization noted in worker evidence |
| `langchain-ai/langgraph` `88bcebd3ffcc98d1ddc0ec80ce65283b8f43e99e` (main HEAD, 2026-12-19) | no tag claimed | C/D | Pregel-style `StateGraph` with channels, supersteps, interrupts | Checkpoint-based thread-scoped persistence (`Checkpoint`, `BaseStore`, checkpointer); README advertises durable execution/resume | Checkpointer resume and interrupts; no mailbox lease/fencing token or CAS artifact txn | Static graph nodes plus conditional edges/commands/subgraphs; explicit graph DAG; no dynamic agent registry | Resume from checkpoint; single-writer per thread; deployment/DB concurrency dependent; channel-based state exchange | No agent mailbox lease/ACK; checkpointer concurrency not a fencing lease; no typed artifact refs/CAS transaction; tag-level pin not recorded |
| `crewAIInc/crewAI` `a5c89583e652d168a6bf265814d77e4eeeb52a72` (main HEAD, 2026-12-21) | `v1.10.0.1` → `8df499d4715f12124c723a37b0c4a45b9b717a61` | C/D | Single-process Python Crews (sequential/hierarchical) and Flows | Task/crew state in memory; no durable WAL mailbox; memory feature separate | No competing-consumer queue, lease, fencing, or ACK | Static `Crew` agents; manager-agent hierarchy; explicit task context dependencies / Flow listeners | No checkpoint/crash replay; single-host OSS; shared task output context | No durable multi-host queue/lease; actual code under `lib/crewai/src/crewai/` (worker's `src/` path was corrected); not a shared-queue swarm |
| `openai/swarm` `6af0b4caf37dca4526dfd98e9fbd8ce36e7eeb22` (main HEAD, 2026-04-15) | no tags | C/D | Stateless client-side `Swarm.run()` loop; tool returning `Agent` performs handoff | Explicitly stateless between calls; no storage | None; no queue/lease/ACK | Ad-hoc Agent objects; dynamic in-process handoffs; implicit conversation history | Caller retry only; single-client topology; messages/context variables | README says replaced by OpenAI Agents SDK; not archived per worker API fetch but deprecated/stateless; not a durable comparator |
| `modelcontextprotocol/modelcontextprotocol` `4f01812225e7f3862d9ebf19de6b8e173e253102` (main HEAD, 2026-12-19) | tag `2026-07-28` → `5f5440bb26a62e2cf3440b92da5a667efa03b267` | C/D | Client–host–server JSON-RPC for tools/resources/prompts; no orchestrator | State lives in host/server implementation; spec defines no WAL/replay/checkpoint | Request/response/notifications; no lease/fencing/ACK or CAS | Tools/resources/prompts discovery per session; no agent membership registry or dependency DAG | Implementation-defined reconnect; client-server topology; tool/resource calls, not agent-to-agent messaging | Deliberately leaves durability/coordination to hosts; canonical repo renamed from `specification` (old URL redirects); no subagent contract |
| `a2aproject/A2A` `bdd9c9edfaeb11c33714fee059bd73c65ddda4d9` (main HEAD, 2026-12-15) | `v1.0.0` → `173695755607e884aa9acf8ce4feed90e32727a1`; `v1.0.1` → `3303592588e388e62e0f69f701af531d2f4e3991` | C/D | Agent-to-agent RPC operations (`SendMessage`, streaming, task get/list/cancel); AgentCard discovery | Task state opaque/agent-owned; spec does not mandate shared durable queue | No shared lease/fencing/ACK mailbox; task query/cancel RPC only | AgentCard discovery; delegation via SendMessage; no membership heartbeat or dependency DAG primitive | Push/SSE reconnect hints; federated HTTP endpoints; JSON-RPC/gRPC/REST bindings | No WAL replay/claim queue; `google-a2a/A2A` and `google/A2A` redirect to canonical `a2aproject/A2A` in GitHub API; durability left to implementors |

**Discovery note (limited):** the swarm's `swarm-comparators` task ran a small
set of GitHub repository-search queries for minimalist shared-queue agent
swarms and found no obvious direct comparator in its top results. This is a
limited negative search result, not evidence that no such project exists.

## 2. Deep-Dive Findings (7 task groups, 12 repositories + discovery check)

### 2.1 Durable execution: Temporal and Cadence (deepest code/docs evidence)

Temporal's pinned snapshot (`8e93fea…`) README describes a durable execution
platform with resilient workflows and retries, and states its Cadence lineage.
The verified architecture document
(`docs/architecture/history-service.md`) explains that a cluster fixes its
history-shard count at creation, each History Service instance owns a subset of
shards coordinated by `ShardController` using Ringpop membership, and each shard
tracks a monotonically increasing `RangeID` used for fencing. The persistence
interface (`common/persistence/data_interfaces.go`) exposes
`PreviousRangeID`/`ShardOwnershipLostError` conditional-update semantics;
matching's backlog manager (`service/matching/backlog_manager.go`) handles
range-ID takeover for task queues. Cadence's pinned commit (`9a5c031…`) README
lists multiple services plus Cassandra/MySQL/PostgreSQL and optional Kafka/ES;
its `service/history/shard/context.go` and `service/history` directory tree
were fetched and show shard/execution/queue processing paths.

**Evidence corrections:** the worker originally cited
`service/history/historyEngine.go` and `common/persistence/dataInterfaces.go`;
those exact paths return 404 at the pinned commit and were corrected here to
verified paths (`service/history/README.md`, `docs/architecture/history-service.md`,
`common/persistence/data_interfaces.go`, `service/matching/backlog_manager.go`).
The commit `8e93fea…` is the observed main HEAD, not the `v1.33.0` tag target
(`27a8c6b…`); the tag target is recorded separately. Cadence's `9a5c031…` is
the observed master HEAD, while `v1.4.6` points to `38f144a…`.

**Lesson for Mansio:** RangeID-style monotonic fencing (validated on every
conditional write) is a concrete precedent for Mansio's fence checks on
renew/ACK/state transitions; event-history replay and shard ownership are a
heavier operational model than an embedded SQLite WAL mailbox. No native CAS
artifact store or agent-to-agent typed envelope was evidenced.

### 2.2 Message brokers: NATS JetStream and RabbitMQ

NATS at `v2.15.4` commit `0045630…` implements file-backed streams
(`server/filestore.go`) and clustered JetStream (`server/jetstream_cluster.go`)
with Raft; `server/consumer.go` defines `AckPolicy`, `AckWait`, `MaxDeliver`, and
`MaxAckPending` for server-side delivery/redelivery and backpressure. The
documentation page `docs.nats.io/concepts/jetstream` describes persistence and
server-side consumer progress. Redelivery is timer/consumer-offset based, not a
monotonic fencing token: after a lease-like timeout the server can redeliver
while the original consumer is still alive or partitioned unless the
application layers idempotency/fencing.

RabbitMQ at `v4.4.2` commit `9ece0b3…` README documents AMQP exchanges/bindings
queues, Streams, MQTT/STOMP, clustering, and quorum queues. Channel ACK/NACK,
prefetch QoS, and redelivery are broker queue semantics; there is no shared
workflow lease/CAS transaction observed. RabbitMQ source internals were not
deeply audited in this bounded run (depth L).

**Lesson:** NATS's consumer control fields are useful prior art for retry
limits/backpressure atop Mansio's fence checks, but a timer alone is not a
fencing lease. Broker-side durable logs do not supply Mansio's typed envelope +
CAS artifact commit semantics.

### 2.3 Distributed actors: Ray and Akka

Ray at `ray-2.61.0` commit `57eb444…` README describes Tasks, Actors, and
Objects, and `src/ray/object_manager/plasma/store.cc` is present at the pinned
commit as the Plasma object-store implementation. The worker notes GCS/raylet
control-plane and lineage/object reconstruction behavior, but the old GCS source
and architecture doc paths it initially cited were absent at the pinned tag
(404/moved), so those internals are **not** code-verified here. Ray provides
in-memory control and ephemeral object-store primitives, not a durable mailbox
with lease/fencing/ACK and CAS artifacts.

Akka at `v2.8.8` commit `a7ebe0c…` has verified typed-actor documentation
(`akka-docs/src/main/paradox/typed/actors.md`), `PersistentActor.scala` and
`ClusterSharding.scala` at the pinned tag. Its `LICENSE` is Business Source
License 1.1. Akka provides actor supervision, per-actor persistence
(journal/snapshot), cluster membership/gossip, and sharding; these are useful
precedents for typed protocols and supervision, but not a shared WAL mailbox
with per-message fencing and CAS artifact dependencies.

### 2.4 Multi-agent frameworks: AutoGen and LangGraph

AutoGen's pinned main (`8390985…`) README states the project is archived and
recommends the successor Microsoft Agent Framework; `_terminations.py` contains
conversation termination conditions (`StopMessageTermination`,
`MaxMessageTermination`, etc.). Its AgentChat team execution is in-memory with
no durable mailbox/lease/fencing/replay evidenced.

LangGraph at `88bcebd…` README advertises low-level stateful orchestration with
durable execution/resume, interrupts, memory, and deployment; `state.py` imports
`StateGraph`, `Pregel`, `Checkpoint`, `BaseStore`, `BaseCache`, channels such as
`LastValue`, and `START`/`END`. LangGraph's checkpoint-per-thread model is the
closest graph/durability comparator, but the checkpoint is not a competing-
consumer lease with fencing and it does not define a CAS artifact reference
contract. No LangGraph tag pin was recorded; the commit is the observed HEAD.

### 2.5 Minimalist swarms and shared-queue comparators: CrewAI, OpenAI Swarm, discovery

CrewAI at pinned commit `a5c8958…` has actual source paths
`lib/crewai/src/crewai/crew.py`, `.../flow/flow.py`, and `.../task.py`
(verified; the worker's `src/crewai/...` paths were wrong and corrected). The
code defines `class Crew`, `kickoff`, `Process.sequential` /
`Process.hierarchical`, and Flow `@listen`/`@start`; the README states MIT and
Crews/Flows. It is single-process orchestration with no shared queue/lease/
fencing/ACK observed.

OpenAI Swarm at `6af0b4c…` (main, no tags; pushed 2026-04-15) README labels the
project as replaced by the OpenAI Agents SDK and stateless between calls;
`swarm/core.py` implements the client loop and handoff via returning `Agent`
objects. The worker's GitHub API fetch recorded `archived=false`; the relevant
fact is deprecation/statelessness, not archival. A small GitHub-search sweep
found no obvious shared-queue minimalist swarm in top results; this is a
limited discovery gap, not proof of whitespace.

### 2.6 Agent protocols: MCP and A2A

MCP's canonical repo at pinned commit `4f01812…` (tag `2026-07-28` →
`5f5440b…`) has pinned `schema/2026-07-28/schema.json` and README; it defines
Tools/Resources/Prompts over JSON-RPC and schemas for tool inputs/outputs.
There is no lease/fencing/ACK, dependency DAG, durable WAL, or CAS artifact
contract in the fetched spec/schema; MCP is a capability/tool interface, not a
durable agent mailbox.

A2A's canonical repo `a2aproject/A2A` at `bdd9c9e…` (tags `v1.0.0`/`v1.0.1`
resolved separately) has pinned `docs/specification.md` describing AgentCard
discovery, Task/Message/Artifact/Part data model, and JSON-RPC/gRPC/REST
operations including SendMessage/streaming/task operations. Task state is
agent-owned/opaque, and durability/membership/ack semantics are left to
implementations. GitHub API redirects show `google-a2a/A2A` and `google/A2A`
resolving to `a2aproject/A2A`; treat the canonical URL accordingly.

## 3. Verified Citation Table

All URLs below returned HTTP 200 during the 2026-12-21 audit. Commit pins were
resolved with GitHub API and/or `git ls-remote`; branch-HEAD snapshots and tag
targets are distinguished so a moving branch cannot be misrepresented as a tag.

| Primary source URL (pinned where possible) | Verified date/commit/tag | Precise claim | Relevance to Mansio |
|---|---|---|---|
| https://raw.githubusercontent.com/temporalio/temporal/8e93fea2dcac3b517f0bd1d3522f85d745e81b05/README.md | commit 2026-12-21; main HEAD; `v1.33.0`→`27a8c6b…` | Temporal describes durable workflow execution with failure handling/retries and Cadence lineage | Durable execution baseline |
| https://raw.githubusercontent.com/temporalio/temporal/8e93fea2dcac3b517f0bd1d3522f85d745e81b05/docs/architecture/history-service.md | same commit | Fixed history-shard count; shard ownership via Ringpop; monotonic `RangeID` used for fencing | Direct fencing precedent |
| https://raw.githubusercontent.com/temporalio/temporal/8e93fea2dcac3b517f0bd1d3522f85d745e81b05/common/persistence/data_interfaces.go | same commit | `PreviousRangeID`, `ShardOwnershipLostError` on conditional shard updates | Fencing check on persistence |
| https://raw.githubusercontent.com/temporalio/temporal/8e93fea2dcac3b517f0bd1d3522f85d745e81b05/service/matching/backlog_manager.go | same commit | Task-queue backlog persistence and range-ID takeover logic | Queue ownership vs mailbox claim |
| https://raw.githubusercontent.com/cadence-workflow/cadence/9a5c0319bb4a8ecd3f41249820e39dc1f113d87c/README.md | commit 2026-12-19; master HEAD; `v1.4.6`→`38f144a…` | Multi-service engine + Cassandra/MySQL/PostgreSQL/optional Kafka/ES | Multi-host persistence trade-off |
| https://raw.githubusercontent.com/cadence-workflow/cadence/9a5c0319bb4a8ecd3f41249820e39dc1f113d87c/service/history/shard/context.go | same commit | Shard ownership/failover code present at pinned commit | Shard fencing context |
| https://raw.githubusercontent.com/nats-io/nats-server/v2.15.4/server/consumer.go | tag v2.15.4 commit `0045630…` (2026-12-15) | `AckPolicy`, `AckWait`, `MaxDeliver`, `MaxAckPending` delivery controls | Redelivery/backpressure prior art; no fencing epoch |
| https://raw.githubusercontent.com/nats-io/nats-server/0045630c9d65e23d6173642b071d4c5d78d0de87/server/jetstream_cluster.go | same commit | Clustered JetStream Raft-related code path | Multi-host broker topology |
| https://docs.nats.io/concepts/jetstream | accessed 2026-12-21; undated page | JetStream stream/consumer persistence and delivery concepts | Durability contrast |
| https://raw.githubusercontent.com/rabbitmq/rabbitmq-server/v4.4.2/README.md | tag v4.4.2 commit `9ece0b3…` (2026-12-08) | AMQP/Streams/MQTT/STOMP broker with clustering/quorum queues | Broker comparison |
| https://raw.githubusercontent.com/ray-project/ray/ray-2.61.0/README.md | tag ray-2.61.0 commit `57eb444…` (2026-11-30) | Tasks/Actors/Objects distributed execution model | Actor/task contrast |
| https://raw.githubusercontent.com/ray-project/ray/ray-2.61.0/src/ray/object_manager/plasma/store.cc | same tag | Plasma object-store implementation present at pinned tag | Ephemeral object store contrast |
| https://raw.githubusercontent.com/akka/akka/v2.8.8/akka-docs/src/main/paradox/typed/actors.md | tag v2.8.8 commit `a7ebe0c…` (2024-10-28) | Typed actor `Behaviors.receive`/`ActorRef` protocol model | Typed message protocol precedent |
| https://raw.githubusercontent.com/akka/akka/v2.8.8/akka-persistence/src/main/scala/akka/persistence/PersistentActor.scala | same tag | Per-actor persistence API path verified | Per-actor durability not shared mailbox |
| https://raw.githubusercontent.com/akka/akka/v2.8.8/LICENSE | same tag | Business Source License 1.1 | License constraint |
| https://raw.githubusercontent.com/microsoft/autogen/8390985108cb1e3881f5f7297765758d8ad2540c/python/packages/autogen-agentchat/src/autogen_agentchat/conditions/_terminations.py | main HEAD 2026-11-12; `v0.4.4`→`bd5a24b…` | Conversation termination condition classes; in-memory team control | Framework limitation |
| https://raw.githubusercontent.com/microsoft/autogen/main/README.md | accessed 2026-12-21; HEAD `8390985…` | README states archived and successor Microsoft Agent Framework | Availability/scope |
| https://raw.githubusercontent.com/langchain-ai/langgraph/88bcebd3ffcc98d1ddc0ec80ce65283b8f43e99e/libs/langgraph/langgraph/graph/state.py | main HEAD 2026-12-19 | `StateGraph`/`Pregel`/`Checkpoint`/`BaseStore`/channels imports | Graph + checkpoint comparator |
| https://raw.githubusercontent.com/langchain-ai/langgraph/main/README.md | accessed 2026-12-21; HEAD `88bcebd…` | Durable execution, interrupts, memory advertised | Durability comparison |
| https://raw.githubusercontent.com/crewAIInc/crewAI/a5c89583e652d168a6bf265814d77e4eeeb52a72/lib/crewai/src/crewai/crew.py | main HEAD 2026-12-21; `v1.10.0.1`→`8df499d…` | `Crew`, `kickoff`, sequential/hierarchical process code | In-process orchestration contrast |
| https://raw.githubusercontent.com/crewAIInc/crewAI/a5c89583e652d168a6bf265814d77e4eeeb52a72/lib/crewai/src/crewai/flow/flow.py | same commit | `Flow` decorators (`@start`/`@listen`) code | Event/flow contrast |
| https://raw.githubusercontent.com/openai/swarm/main/README.md | main HEAD 2026-04-15; no tags | README says replaced by OpenAI Agents SDK; stateless with Agents+handoffs | Minimal stateless swarm |
| https://raw.githubusercontent.com/openai/swarm/main/swarm/core.py | same commit | Client run loop with handoff via returning `Agent` | Code proof of no queue/lease/ACK |
| https://raw.githubusercontent.com/modelcontextprotocol/modelcontextprotocol/4f01812225e7f3862d9ebf19de6b8e173e253102/schema/2026-07-28/schema.json | main HEAD 2026-12-19; tag `2026-07-28`→`5f5440b…` | Tool input/output schemas plus resource/prompt schema; no lease/WAL primitives | Protocol/capability layer |
| https://raw.githubusercontent.com/a2aproject/A2A/bdd9c9edfaeb11c33714fee059bd73c65ddda4d9/docs/specification.md | main HEAD 2026-12-15; `v1.0.0`/`v1.0.1` tags resolved | AgentCard/Task/Artifact/Message and RPC/streaming specification | Interoperability layer without shared queue |

## 4. Design Lessons for Mansio v1 (evidence-grounded, not novelty claims)

1. **Keep monotonic fencing on every transition, and document it as a
   first-class invariant.** Temporal's `RangeID`/`ShardOwnershipLostError`
   pattern is a concrete precedent; NATS `AckWait` redelivery is a useful
   timeout/backpressure pattern but not sufficient without idempotency/fencing.
   Mansio's mailbox fence must remain checked atomically with ACK/renew/state
   changes.
2. **Expose retry/backpressure controls rather than only a raw lease.**
   `AckWait`, `MaxDeliver`, `MaxAckPending` (NATS) and prefetch/QoS (RabbitMQ)
   are mature consumer-governance primitives; adding explicit retry-window and
   pending-limit policies atop leases would make failure behavior observable.
3. **Distinguish task mailbox from workflow/checkpoint history.** Temporal and
   Cadence retain event histories and replayed workflow state; LangGraph keeps
   per-thread checkpoints; Mansio's mailbox records messages/leases/ACKs and
   CAS artifacts. A durable dependency/workflow layer should not overload the
   mailbox row with unbounded workflow state.
4. **Typed envelopes and content-addressed artifacts are complementary to
   protocols, not substitutes.** Akka typed actors, MCP tool schemas, and A2A
   Message/Part/Artifact models show typed interaction surfaces; Mansio's
   envelope + `ArtifactRef` can act as the durable handoff substrate under
   MCP/A2A-style adapters, but protocol compatibility must be tested separately.
5. **Embedded single-writer SQLite is a deliberate simplicity/scale trade-off.**
   Temporal/Cadence require external databases and multi-service clusters;
   NATS uses Raft; Ray uses a GCS head; Akka uses peer gossip/sharding. Mansio
   should document write-throughput/concurrency limits and future ownership/
   sharding strategy rather than claim distributed parity from one local WAL.
6. **Minimalist swarm frameworks leave durability open.** CrewAI and OpenAI
   Swarm explicitly or structurally omit shared durable queues/leases; this is
   an opportunity for a small durable coordination layer, but the bounded search
   here is not evidence that no other project occupies that space.
7. **A2A and MCP leave suffix coordination semantics to implementors.** Neither
   protocol specifies a shared lease/fencing queue or CAS artifact transaction;
   Mansio should interoperate as a durable transport/coordination layer rather
   than compete at the wire-format layer.

## 5. Evidence Limits and Audit Notes

- This bounded run did not execute fault injection, crash-recovery, split-brain,
  or performance benchmarks against these systems; claims are architecture/source
  observations at pinned snapshots, not measured superiority.
- Worker citations were independently checked on 2026-12-21: all 27 finding URLs
  returned HTTP 200; 12 repository pins resolved via GitHub API/`git ls-remote`.
  During the later audit, unauthenticated GitHub API rate limiting was reached,
  so tag-target checks after that point used `git ls-remote` and raw/URL fetches.
- Corrections applied to worker output: Temporal `service/history/historyEngine.go`
  and `common/persistence/dataInterfaces.go` were not present at the pinned
  commit; verified paths are used above. CrewAI `src/crewai/...` paths were not
  present; verified paths are under `lib/crewai/src/crewai/`. Branch HEAD commits
  (e.g., Temporal `8e93fea…`, Cadence `9a5c031…`, CrewAI `a5c8958…`, MCP
  `4f01812…`, A2A `bdd9c9e…`) are explicitly distinguished from tag targets.
- RabbitMQ, Ray GCS internals, parts of Cadence shard internals, and some
  framework code paths were only documentation/limited-depth evidence; they are
  marked **L/D** in the matrix and should be re-inspected before making detailed
  implementation claims.
- The final review text was assembled/edited by the orchestrator after the live
  workers; it is not a purely autonomous worker output. Raw prompts, outputs,
  events, artifacts, and hashes are preserved under `research/background/results/`.

### Related Work notes for `mansio-paper` (concise)

Durable workflow engines (Temporal, Cadence) provide event-sourced history
replay, sharded ownership and RangeID fencing, at the cost of multi-service
databases; message brokers (NATS JetStream, RabbitMQ) provide durable streams,
consumer ACK timers/redelivery and clustering but no monotonic per-message
fencing/CAS transaction; actor systems (Ray, Akka) provide tasks/actors,
lineage/supervision and typed messages but not a shared durable mailbox;
multi-agent frameworks (AutoGen, LangGraph) offer conversation/graph
orchestration and checkpoints, while minimalist swarms (CrewAI, OpenAI Swarm)
leave shared durability open; MCP and A2A standardize capability and agent
interoperability but leave durable task/membership/fencing semantics to
implementors. These observations position Mansio's WAL mailbox + lease/fence +
typed envelope + CAS artifact as a distinct coordination layer in the reviewed
bounded set, while leaving empirical performance and fault-tolerance claims to
separate experiments.
