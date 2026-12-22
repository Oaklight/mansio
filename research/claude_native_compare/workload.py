"""Fixed matched workload for the Claude-native/Mansio/hybrid comparison."""

from __future__ import annotations

ACCESS_DATE = "2026-12-21"

OBJECTIVE = (
    "Conduct a bounded, evidence-based background literature and open-source "
    "architecture review for Mansio v1, a database-first durable multi-agent "
    "coordination layer (SQLite WAL mailbox, leases/fencing/ACK, typed "
    "envelopes, CAS artifacts). Investigate actual open-source GitHub "
    "repositories, not only product docs or papers: temporalio/temporal, "
    "Cadence, nats-io/nats-server (JetStream), rabbitmq/rabbitmq-server, "
    "ray-project/ray, akka/akka, microsoft/autogen, langchain-ai/langgraph, "
    "OpenAI Swarm (verify availability), crewAIInc/crewAI, google-a2a/A2A "
    "(verify canonical org/name), and modelcontextprotocol/specification. "
    "Prioritize 5-8 high-value deep dives over a broad superficial list; use "
    "GitHub searches/API to discover additional direct comparators and verify "
    "repository names/tags/availability. For each repository, pin the verified "
    "commit SHA and/or tag, record GitHub URL and specific code paths, and "
    "compare: execution model, durable state, claim/lease/ack, agent "
    "membership, dynamic delegation, dependency graph, crash recovery, "
    "multi-host topology, and agent-to-agent communication. Identify gaps and "
    "evidence limits; avoid marketing claims. Produce a cited comparison "
    "matrix, design lessons for Mansio, and concise Related Work notes "
    "suitable for the mansio-paper. Every citation must be fetched and "
    "verified during the run; do not fabricate URLs, commits, paths, dates, "
    "or claims."
)

PROJECTS = {
    "P1": "infrastructure-coordination",
    "P2": "agent-coordination",
    "BOTH": "cross-project",
}

TASKS = {
    "T1_durable_workflows": {
        "task_id": "T1_durable_workflows",
        "project": "P1",
        "kind": "literature",
        "title": "Durable workflow systems: Temporal and Cadence",
        "dependencies": [],
        "prompt": (
            "Deep-dive temporalio/temporal and Cadence (verify canonical org: "
            "cadence-workflow/cadence vs uber/cadence) using actual GitHub "
            "source/docs fetched with curl/git. Pin commit SHA/tag and code "
            "paths; compare execution model, durable state, claim/lease/ack, "
            "membership, dynamic delegation, dependency graph, crash recovery, "
            "multi-host topology, agent communication, and gaps. Cite 2-4 "
            "verified primary sources; never fabricate URLs/commits/paths/dates."
        ),
    },
    "T2_message_brokers": {
        "task_id": "T2_message_brokers",
        "project": "P1",
        "kind": "literature",
        "title": "Message brokers: NATS JetStream and RabbitMQ",
        "dependencies": [],
        "prompt": (
            "Deep-dive nats-io/nats-server (JetStream) and "
            "rabbitmq/rabbitmq-server using actual GitHub source/docs fetched "
            "with curl/git. Pin commit SHA/tag and code paths; compare durable "
            "streams/queues, ACK/redelivery/backpressure, lease/fencing, "
            "crash recovery, clustering/topology, agent communication, gaps. "
            "Cite 2-4 verified primary sources; no fabricated claims."
        ),
    },
    "T3_distributed_actors": {
        "task_id": "T3_distributed_actors",
        "project": "P1",
        "kind": "literature",
        "title": "Distributed actor systems: Ray and Akka",
        "dependencies": [],
        "prompt": (
            "Deep-dive ray-project/ray and akka/akka using actual GitHub "
            "source/docs fetched with curl/git. Pin commit SHA/tag and code "
            "paths; compare tasks/actors/objects, durable state, lease/ACK "
            "semantics, membership, delegation, dependency graph, crash "
            "recovery, topology, messaging, gaps. Cite 2-4 verified primary "
            "sources; no fabricated claims."
        ),
    },
    "T4_durability_primitives": {
        "task_id": "T4_durability_primitives",
        "project": "P1",
        "kind": "literature",
        "title": "Cross-cutting durability and fencing primitives",
        "dependencies": [],
        "prompt": (
            "Compare durable primitives across the infrastructure systems "
            "(Temporal/Cadence, NATS/RabbitMQ, Ray/Akka, plus LangGraph "
            "where relevant): WAL/event history, leases/heartbeats, monotonic "
            "fencing/ownership tokens, idempotency/ACK, CAS/artifact storage, "
            "recovery/topology. Fetch and verify primary source paths at pinned "
            "commits; cite 2-4 verified sources; distinguish verified evidence "
            "from inference and list gaps."
        ),
    },
    "T5_multi_agent_frameworks": {
        "task_id": "T5_multi_agent_frameworks",
        "project": "P2",
        "kind": "literature",
        "title": "Multi-agent frameworks: AutoGen and LangGraph",
        "dependencies": [],
        "prompt": (
            "Deep-dive microsoft/autogen and langchain-ai/langgraph using "
            "actual GitHub source/docs fetched with curl/git. Pin commit "
            "SHA/tag and code paths; compare execution model, durable state, "
            "claim/lease/ack, membership, delegation, dependency graph, crash "
            "recovery, topology, agent communication, gaps. Cite 2-4 verified "
            "sources; no fabricated claims."
        ),
    },
    "T6_minimalist_swarms": {
        "task_id": "T6_minimalist_swarms",
        "project": "P2",
        "kind": "literature",
        "title": "Minimalist swarms and shared-queue comparators",
        "dependencies": [],
        "prompt": (
            "Deep-dive crewAIInc/crewAI and openai/swarm (verify availability "
            "and deprecation/archival status) and run a bounded GitHub search "
            "for direct shared-queue/minimalist agent swarm comparators. Pin "
            "commit/tag and actual code paths; compare durability, shared "
            "queue/lease/ACK, membership, delegation, dependency graph, "
            "recovery, topology, communication, gaps. Cite 2-4 verified "
            "sources; label search limitations; no fabricated claims."
        ),
    },
    "T7_agent_protocols": {
        "task_id": "T7_agent_protocols",
        "project": "P2",
        "kind": "literature",
        "title": "Agent protocols: MCP and A2A",
        "dependencies": [],
        "prompt": (
            "Deep-dive modelcontextprotocol/modelcontextprotocol (verify rename "
            "from specification) and A2A (verify canonical org; google-a2a/"
            "google redirects) using actual GitHub source/docs fetched with "
            "curl/git. Pin commit/tag and spec/code paths; compare protocol "
            "scope, durable state, membership, delegation, dependency graph, "
            "recovery, topology, messaging, gaps. Cite 2-4 verified sources; "
            "no fabricated claims."
        ),
    },
    "T8_synthesis": {
        "task_id": "T8_synthesis",
        "project": "BOTH",
        "kind": "synthesis",
        "title": "Cross-project synthesis and Related Work notes",
        "dependencies": [
            "T1_durable_workflows",
            "T2_message_brokers",
            "T3_distributed_actors",
            "T4_durability_primitives",
            "T5_multi_agent_frameworks",
            "T6_minimalist_swarms",
            "T7_agent_protocols",
        ],
        "prompt": (
            "Aggregate all seven evidence tasks into a cited literature and "
            "repository review: comparison matrix, verified citation table, "
            "design lessons for Mansio, concise Related Work notes, and "
            "evidence limits/gaps. Cite only verified evidence supplied by the "
            "dependency tasks; flag uncertainty; do not fabricate."
        ),
    },
}

TASK_ORDER = list(TASKS)
PROJECT_TASKS = {
    "P1": [tid for tid in TASK_ORDER if TASKS[tid]["project"] == "P1"],
    "P2": [tid for tid in TASK_ORDER if TASKS[tid]["project"] == "P2"],
    "BOTH": [tid for tid in TASK_ORDER if TASKS[tid]["project"] == "BOTH"],
}

OUTPUT_SCHEMA = """\
Return ONLY one JSON object (no markdown fence, no extra prose):
{
  "task_id": "<task_id>",
  "kind": "literature" | "synthesis",
  "project": "P1" | "P2" | "BOTH",
  "summary": "one-paragraph synthesis for this task",
  "findings": [
    {"source_title": "...", "url": "https://...", "date_text": "...",
     "claim": "precise claim supported by the fetched source/code path",
     "relevance": "why it matters for Mansio", "accessed": "2026-12-21"}
  ],
  "repositories": [
    {"repo": "owner/name", "url": "https://github.com/owner/name",
     "commit": "full 40-char lowercase hex SHA or exact unverified",
     "ref": "tag/branch",
     "source_paths": ["path:lines"], "execution_model": "...",
     "durable_state": "...", "claim_lease_ack": "...",
     "agent_membership": "...", "dynamic_delegation": "...",
     "dependency_graph": "...", "crash_recovery": "...",
     "multi_host_topology": "...", "agent_communication": "...",
     "gaps": ["..."]}
  ],
  "notes_markdown": "markdown notes with citations and caveats",
  "messages": [{"recipient": "coordinator|lead|peer|alpha|beta|gamma|worker-1|worker-2|worker-3|auditor", "text": "short update"}],
  "subtasks": []
}
For synthesis tasks include `report_markdown` with the full review.
"""

RECOVERY_TASK = {
    "task_id": "R1_recovery_probe",
    "project": "P2",
    "kind": "literature",
    "title": "Recovery probe: verify OpenAI Swarm repository availability/commit",
    "dependencies": [],
    "prompt": (
        "Fetch https://api.github.com/repos/openai/swarm and "
        "https://raw.githubusercontent.com/openai/swarm/6af0b4caf37dca4526dfd98e9fbd8ce36e7eeb22/README.md "
        "with curl/git. Verify whether the repo is archived/deprecated, "
        "verify the commit exists, and return the literature JSON using the "
        "standard output schema with one finding and one repository entry."
    ),
}


def task_payload(task_id: str) -> dict:
    return dict(TASKS[task_id])
