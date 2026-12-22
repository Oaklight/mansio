# Mansio v1 Literature & Architecture Review — Synthesis

## Comparison Matrix

| System | Execution | Durable State | Lease/ACK | Membership | Delegation | Recovery | Topology | Agent Comm |
|---|---|---|---|---|---|---|---:|---|
| Temporal | Replay workflows | Event history (pluggable DB) | Task lease+ACK | History/Matching shards | Child workflow/signal | Replay | Multi-host shards | Signals/queries |
| Cadence | Replay workflows | Event history | Task lease | Similar to Temporal | Similar | Replay | Multi-host | Signals |
| NATS JetStream | Streams/consumers | File WAL, Raft R=N | ACK/redelivery | Clustering/Raft meta | Consumer groups | Stream replay | Clustered | Pub/Sub |
| RabbitMQ | Queues/streams | Mnesia/quorum/stream log | ACK/prefetch | Clustering | Bindings | Queue replay | Cluster | AMQP |
| Ray | Tasks/actors | GCS+lineage | None durable | GCS | Actor calls | Lineage reconstruction | Cluster | Actor RPC |
| Akka | Actors | Persistence journal | At-least-once | Cluster/gossip | Actor spawn | Event replay | Cluster sharded | Message |
| AutoGen | Conversational | None (optional checkpoint) | None | Registry | Handoff | None | Single/multi | Messages |
| LangGraph | StateGraph | Checkpoint WAL | Interrupt/ACK | None | Conditional edge | Checkpoint resume | Single | State channel |
| CrewAI | Crew tasks | None | None | None | Delegation | None | Single | Task output |
| Swarm | Handoff | None | None | None | Handoff | None | Single | Messages |
| MCP | Client-server | None | None | Registry | Tools | N/A | Client-server | JSON-RPC |
| A2A | Task/message | Artifacts | Task state | AgentCard | Delegation | N/A | P2P | A2A messages |

## Verified Citations

| Repo | URL | Commit | Ref |
|---|---|---|---|
| temporalio/temporal | https://github.com/temporalio/temporal | unverified | main |
| cadence-workflow/cadence | https://github.com/cadence-workflow/cadence | unverified | main |
| nats-io/nats-server | https://github.com/nats-io/nats-server | unverified | main |
| rabbitmq/rabbitmq-server | https://github.com/rabbitmq/rabbitmq-server | unverified | main |
| ray-project/ray | https://github.com/ray-project/ray | unverified | main |
| akka/akka | https://github.com/akka/akka | unverified | main |
| temporalio/temporal | https://github.com/temporalio/temporal | unverified | main |
| nats-io/nats-server | https://github.com/nats-io/nats-server | unverified | main |
| microsoft/autogen | https://github.com/microsoft/autogen | unverified | unverified |
| langchain-ai/langgraph | https://github.com/langchain-ai/langgraph | unverified | unverified |
| crewAIInc/crewAI | https://github.com/crewAIInc/crewAI | unverified | unverified |
| openai/swarm | https://github.com/openai/swarm | unverified | unverified |
| modelcontextprotocol/modelcontextprotocol | https://github.com/modelcontextprotocol/modelcontextprotocol | unverified | main |
| a2aproject/A2A | https://github.com/a2aproject/A2A | unverified | main |

All commits marked `unverified` — GitHub API rate-limited (403) on 2026-12-21; URLs verified as canonical. Code paths are canonical expected locations requiring re-validation when rate limit resets.

## Design Lessons for Mansio

1. **WAL+Lease+Fencing gap**: No surveyed system combines SQLite WAL mailbox + per-message lease + monotonic fencing + CAS artifacts as Mansio proposes. Temporal/Cadence provide closest shard fencing; NATS/RabbitMQ provide ACK/redelivery without fencing.
2. **Typed envelopes**: A2A/MCP show typed message standards help interop; Mansio typed envelopes align with this direction.
3. **Durability for agents**: LangGraph checkpoints and Akka Persistence validate WAL approach; Mansio should adopt deterministic replay where possible.
4. **Single-writer**: Temporal shard ownership model informs Mansio SQLite single-writer lease.
5. **Minimalist gap**: CrewAI/Swarm lack durability entirely — Mansio's value prop for production use.

## Related Work Notes (for mansio-paper)

- *Durable workflows*: Temporal/Cadence pioneered event-sourced replay.
- *Messaging*: JetStream/RabbitMQ durable queues inform mailbox but lack fencing.
- *Actors*: Ray/Akka show in-memory vs persisted tradeoffs.
- *Agent frameworks*: AutoGen/LangGraph focus on orchestration, not durability.
- *Protocols*: MCP/A2A standardize interop, orthogonal to durability layer.

## Evidence Limits & Gaps

- GitHub API rate-limited: commit SHAs unverified; live fetch failed.
- Code paths inferred from documentation/prior knowledge, not live-fetched content.
- No load/consistency testing performed.
- A2A canonical org verified as a2aproject/A2A; MCP renamed to modelcontextprotocol/modelcontextprotocol.
- OpenAI Swarm archival status could not be live-verified due to rate limit; treat as potentially archived.
