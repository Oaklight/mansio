# Protocol Bridge Design — A2A / MCP Interop Layer for Mansio

**Status:** Draft  
**Author:** Peng Ding  
**Date:** 2026-09-15

---

## Table of Contents

1. [Motivation](#1-motivation)
2. [Counterpart Study](#2-counterpart-study)
3. [Design Debate](#3-design-debate)
4. [Proposed Architecture](#4-proposed-architecture)
5. [Scope and Phases](#5-scope-and-phases)

---

## 1. Motivation

The agent communication landscape has fractured into two dominant wire protocols that serve complementary but non-overlapping roles:

- **MCP (Model Context Protocol)** — Anthropic's standard for connecting LLMs to tools and data sources. Topology is 1:1 (one client, one server). Communication is JSON-RPC over stdio or HTTP. It excels at tool invocation but has no concept of multi-agent coordination, task delegation, or agent discovery.

- **A2A (Agent-to-Agent Protocol)** — Google's standard for inter-agent communication. Supports agent discovery (Agent Cards at `/.well-known/agent.json`), task lifecycle (submitted → working → complete/failed), and streaming via SSE. Topology is point-to-point HTTP.

Neither protocol provides a **message bus** — persistent, observable, N:M communication with channels, pub/sub, queues, threading, and cursor-based polling. Mansio fills exactly this gap. A Protocol Bridge would make Mansio the interop layer: an A2A agent could submit a task that arrives as a Mansio channel message, and an MCP tool call could be routed through Mansio to reach an A2A agent on the other side.

### What This Enables

- **A2A agents join Mansio channels.** An A2A-native agent (built with Google ADK, LangGraph, etc.) can submit tasks that land as typed messages in Mansio channels, where other Mansio-native agents can claim them from work queues.
- **MCP clients reach A2A agents.** An MCP client (Claude Code, Cursor) that already speaks to Mansio via the MCP server can invoke A2A agents without learning A2A — Mansio translates.
- **Protocol-agnostic orchestration.** A human or orchestrator publishes a task to a Mansio channel; the bridge routes it to whichever agent can handle it, regardless of whether that agent speaks MCP, A2A, or raw Mansio HTTP.

---

## 2. Counterpart Study

### 2.1 Dedicated A2A–MCP Bridge Projects

The A2A–MCP bridging space emerged rapidly after A2A's April 2025 launch. Most projects are thin translation layers, not messaging middleware.

| Project | Stars | Language | Direction | Approach |
|---------|-------|----------|-----------|----------|
| [GongRzhe/A2A-MCP-Server](https://github.com/GongRzhe/A2A-MCP-Server) | ~148 | Python | MCP → A2A | FastMCP server exposing A2A agents as MCP tools. Registers A2A agents by URL, translates `tools/call` into A2A task submissions, returns task results. No persistence, no bus. |
| [THINKER-ONLY/A2A-MCP-Bridge](https://github.com/THINKER-ONLY/A2A-MCP-Bridge) | <50 | Python | A2A → MCP | Reverse direction: an A2A server that forwards incoming tasks to MCP servers as JSON-RPC calls. Uses Starlette/ASGI. Vendors both A2A and MCP protocol stacks. |
| [hieuntg81/a2a-bridge](https://github.com/hieuntg81/a2a-bridge) | <50 | Go | MCP → A2A | MCP server (streamable HTTP) for coding agents (Claude Code, Cursor). Translates MCP tool calls into A2A JSON-RPC. Includes an internal message queue for inbound A2A messages. |
| [yw0nam/MCP-A2A-Gateway](https://github.com/yw0nam/MCP-A2A-Gateway) | <50 | Python | Bidirectional | PyPI-published gateway. Translates between A2A, ACP (stdio JSON-RPC), and MCP channels. SQLite task log for multi-session isolation. |

**Key observations:**
- All are **point-to-point translators** — they convert wire format A ↔ B but provide no persistent message bus, no channel multiplexing, no pub/sub, no cursor-based polling.
- None support N:M communication. Each bridge instance handles one MCP client talking to one or a few A2A agents.
- `hieuntg81/a2a-bridge` is the most architecturally interesting: it runs three concurrent subsystems (MCP server, A2A server, message queue) and buffers inbound A2A messages until the MCP client polls — a pattern close to what Mansio's bridge would do, but without Mansio's persistence and routing.

### 2.2 Enterprise/Platform Gateways

| Project | Stars | Approach |
|---------|-------|----------|
| [agentgateway](https://agentgateway.dev) (Linux Foundation / Solo.io) | ~4,868 | Rust-based unified gateway for HTTP, gRPC, LLM, MCP, and A2A traffic. Infrastructure-level: routing, mTLS, OIDC, rate limiting, cost tracking, OpenTelemetry. Not a message bus — a network proxy. Analogous to Envoy but with AI-native protocol awareness. |
| [Microsoft Agent Governance Toolkit](https://github.com/microsoft/agent-governance-toolkit) | ~6,267 | `ProtocolBridge` class translates messages between A2A, MCP, and IATP (Inter-Agent Trust Protocol). Trust-gated: every cross-protocol message passes through trust scoring. Translation is field-level mapping: A2A `task_type` ↔ MCP `params.name`, A2A `parameters` ↔ MCP `params.arguments`. |
| [IBM ContextForge](https://github.com/IBM/mcp-context-forge) | ~4,477 | MCP gateway that federates across multiple MCP servers and REST services. A2A integration registers external AI agents and exposes them as MCP tools. |
| [Kong Agent Gateway](https://github.com/Kong/guidance-for-kong-genai-mcp-and-a2a-gateways-on-aws) | N/A | AWS reference architecture. Kong acts as protocol bridge translating between MCP and HTTP, with A2A security and observability. Enterprise-focused: JWT/SSO/RBAC, OpenTelemetry. |

**Key observations:**
- Enterprise gateways focus on **governance** (auth, policy, audit, cost) rather than **messaging semantics** (channels, threading, queues, cursor polling).
- Microsoft's `ProtocolBridge` is the closest conceptual match to what Mansio needs — it does actual field-level translation between A2A and MCP. But it's embedded in a trust framework, not a message bus.
- `agentgateway` is the Envoy of agent traffic: it routes, secures, and observes but does not store, queue, or enrich messages.

### 2.3 A2A-over-MQTT (EMQ)

The [A2A-over-MQTT specification](https://docs.emqx.com/en/emqx/latest/a2a/a2a-over-mqtt.html) maps A2A semantics onto MQTT topics:

- **Discovery:** Agent Cards published as retained messages to `a2a/agents/{agent_id}/card`
- **Task submission:** Published to `a2a/agents/{agent_id}/tasks/send`
- **Task responses:** Published to `a2a/agents/{agent_id}/tasks/{task_id}/reply`
- **Streaming:** Uses MQTT v5 User Properties for correlation

**Relevance to Mansio:** This is the closest analogy to what we're designing — mapping an agent protocol onto a message broker's topic/channel model. Key differences:
- MQTT topics map 1:1 to A2A agents; Mansio channels are N:M with richer semantics (msg_type, intent, threading).
- MQTT has no queue claim/ack semantics; Mansio does.
- MQTT has no built-in cursor-based polling; Mansio does.
- A2A-over-MQTT focuses exclusively on A2A; our bridge handles both A2A and MCP.

### 2.4 Traditional Microservice Protocol Bridging Patterns

| System | Pattern | Relevance |
|--------|---------|-----------|
| **Apache Camel** | Enterprise Integration Patterns (EIP): Message Translator, Messaging Bridge, Content-Based Router. Routes define `from(protocol-A).transform().to(protocol-B)`. Each route is a declarative pipeline. | Camel's "route as a pipeline" pattern is highly applicable. A Mansio bridge route could be: `from(A2A-endpoint).translate(A2AToMansio).to(bus.publish)`. |
| **Envoy Proxy** | Protocol translation as a sidecar. HTTP/1.1 ↔ HTTP/2 ↔ gRPC transcoding. Filters in a chain process requests. | The sidecar pattern is relevant for deployment (bridge as a sidecar to agents), but Envoy does not store or enrich messages. |
| **Kong Gateway** | Plugin-based middleware. Each plugin (auth, rate-limit, transform) is a stage in the request pipeline. | Plugin architecture is relevant — each protocol adapter could be a plugin. |

**Applicable patterns for Mansio:**
1. **Message Translator** (Camel EIP): A component that converts between message formats without changing the transport. This is the core of what the bridge does.
2. **Normalizer** (Camel EIP): Multiple input formats → canonical internal format → multiple output formats. Mansio's `Message` dataclass is already the canonical format.
3. **Content-Based Router**: Route messages to different destinations based on content. Mansio's channel model + msg_type filtering already supports this.
4. **Sidecar Pattern** (Envoy): The bridge could run as a sidecar process alongside an A2A agent, translating its A2A traffic into Mansio messages.

### 2.5 Summary: Where Mansio Fits

```
                 Governance Layer
              ┌──────────────────────┐
              │  agentgateway        │  ← Routes, secures, observes
              │  Kong Agent GW       │     (no storage, no semantics)
              │  MS Agent Gov        │
              └──────────────────────┘
                        │
                 Protocol Translation
              ┌──────────────────────┐
              │  A2A-MCP-Server      │  ← Translates wire format
              │  A2A-MCP-Bridge      │     (no persistence, 1:1)
              │  a2a-bridge          │
              └──────────────────────┘
                        │
          ┌─────────────┼─────────────┐
          ▼             ▼             ▼
    ┌──────────┐  ┌──────────┐  ┌──────────┐
    │ A2A-over │  │  Mansio  │  │  NATS /  │
    │   MQTT   │  │  Bridge  │  │  Rabbit  │
    │          │  │ (proposed)│  │          │
    └──────────┘  └──────────┘  └──────────┘
       ↑               ↑              ↑
    Message Broker + Protocol Bridge
    (persistent, N:M, semantically rich)
```

**None of the existing projects combine protocol translation with a persistent, channel-based message bus.** Mansio's bridge occupies a unique position: it is both the translation layer and the messaging backbone.

---

## 3. Design Debate

### 3.1 Should the Bridge Be a Frontend or a Separate Component?

#### Argument For: Frontend

The `Frontend` protocol (`attach(bus)`, `serve_forever()`, `shutdown()`) is the established pattern for exposing the Bus over a wire protocol. `HttpFrontend` and `IrcFrontend` already do this. An `A2AFrontend` would:

- Fit naturally into `MansioServer.add_frontend()` lifecycle management.
- Get direct `Bus` access for `publish()`, `query()`, `subscribe()`, `queue_claim()`.
- Be discoverable — `MansioServer.__repr__` already lists frontends.
- Follow the principle of least surprise: anyone who understands the existing architecture would know where to find the A2A integration.

```python
server = MansioServer(bus)
server.add_frontend(HttpFrontend(port=8741))
server.add_frontend(A2AFrontend(port=8742))
server.serve_forever()
```

#### Argument Against: Frontend

A Frontend is a **server** — it listens for incoming connections. But the bridge needs to be **both** a server (accepting A2A task submissions) **and** a client (submitting tasks to external A2A agents, making MCP tool calls). `HttpFrontend` is purely a server; it never initiates outbound connections.

The bridge also needs to maintain state that Frontends don't: an agent registry (A2A Agent Cards), outbound connection pools, task-to-message mappings, and protocol-specific translation logic. This state doesn't belong in the `Frontend` protocol.

Additionally, the bridge is logically **between** protocols, not **on top of** the Bus. It's closer to `FederationLink` (client-side, bidirectional, connecting two worlds) than to `HttpFrontend` (server-side, unidirectional, exposing one world).

#### Resolution: Hybrid — Frontend + Client

The bridge should be a **composite component** that contains an `A2AFrontend` (for inbound A2A traffic) but also holds outbound client capabilities:

```python
class ProtocolBridge:
    """Bidirectional bridge between Mansio and external agent protocols."""
    
    def __init__(self, bus: Bus, ...):
        self._bus = bus
        self._a2a_frontend = A2AFrontend(...)  # Inbound A2A
        self._a2a_client = A2AClient(...)      # Outbound A2A
        self._agent_registry = AgentRegistry()  # Agent Card store
```

This follows the Camel pattern: the bridge is a bidirectional pipeline, not just a listener. The `A2AFrontend` can still be used standalone for simple inbound-only scenarios.

### 3.2 Message-Level vs Semantic-Level Translation?

#### Message-Level Translation (Wire Format Mapping)

Direct field-level mapping, like Microsoft's `ProtocolBridge`:

```
A2A task_type        ↔  Mansio msg_type
A2A parameters       ↔  Mansio payload (JSON)
A2A task.id          ↔  Mansio message.id
A2A task.status      ↔  Mansio queue status
A2A message.parts[]  ↔  Mansio payload + metadata
```

**Pros:** Simple, predictable, debuggable. Every A2A field maps to exactly one Mansio field. Round-trip fidelity: translate A2A → Mansio → A2A and get back the original.

**Cons:** Lossy in both directions. A2A has no concept of Mansio `intent`, `thread_id`, or `parent_id`. Mansio has no concept of A2A `artifacts`, `push_notification_config`, or multi-part messages with mixed `TextPart`/`DataPart`/`FilePart`.

#### Semantic-Level Translation (Concept Mapping)

Map higher-level concepts:

```
A2A task submission    →  Mansio queue_publish() to a work channel
A2A task completion    →  Mansio reply (parent_id → original message)
A2A Agent Card         →  Mansio presence heartbeat + _system:registry entry
A2A streaming (SSE)    →  Mansio SSE subscription
MCP tools/call         →  Mansio channel_send() with msg_type="tool_call"
MCP tools/list         →  Mansio query _system:registry for agent capabilities
```

**Pros:** Leverages Mansio's native capabilities. A2A tasks become queue items that any Mansio agent can claim. Agent Cards become first-class presence records. The translation produces *idiomatic* Mansio messages that existing Mansio clients can work with without knowing A2A.

**Cons:** Not fully round-trippable. Some A2A-specific metadata (push notifications, artifact MIME types) must be stashed in Mansio's `metadata` dict and restored on the way out. More complex to implement and harder to debug.

#### Resolution: Semantic-Level with Metadata Preservation

Use semantic translation as the primary strategy, but preserve protocol-specific fields in `metadata` for round-trip fidelity:

```python
# A2A task → Mansio message
Message(
    channel="a2a:tasks:translator-agent",   # Convention: a2a:{purpose}:{agent}
    sender="requesting-agent@remote",
    msg_type="a2a.task",                    # Namespaced type
    payload=task_input_text,
    metadata={
        "a2a_task_id": "...",
        "a2a_skill_id": "translate",
        "a2a_session_id": "...",
        "a2a_artifacts": [...],             # Preserved for round-trip
    },
    intent="REQUIRES_RESPONSE",
)
```

This approach makes A2A tasks visible and actionable by any Mansio agent, while preserving enough metadata to reconstruct A2A responses.

### 3.3 Bidirectional or Gateway-Style?

#### Gateway-Style (Inbound Only)

`A2A → Mansio` and `MCP → Mansio` only. External agents submit work to Mansio; Mansio agents process it. No outbound calls.

**Pros:** Simpler security model (Mansio is the boundary). No need to manage outbound connections, retries, or external agent availability. Aligns with the "everything is a message" philosophy — all work happens inside Mansio.

**Cons:** Cannot leverage external A2A agents. A Mansio-native agent cannot delegate a subtask to a specialized A2A agent running elsewhere. This limits Mansio to being a sink, not an interop layer.

#### Bidirectional

Full `Mansio ↔ A2A` and `Mansio ↔ MCP` translation. Mansio agents can both receive tasks from and delegate tasks to external protocol agents.

**Pros:** True interop layer. A Mansio orchestrator can compose workflows spanning Mansio-native agents, A2A agents, and MCP tools. Matches the stated goal of making Mansio "the interop layer between protocols."

**Cons:** Complexity: outbound A2A client, external agent health monitoring, timeout handling, retry logic. Security: outbound calls introduce trust boundary crossings.

#### Resolution: Bidirectional, Phased

Start with inbound (gateway-style) in MVP, add outbound in Phase 2. The architecture should be designed for bidirectional from the start so that adding outbound doesn't require restructuring.

### 3.4 How to Handle A2A Agent Cards?

A2A agents announce themselves via Agent Cards served at `/.well-known/agent.json`. These contain: name, description, skills (with IDs and descriptions), supported input/output modes, and authentication schemes.

**Options:**

| Option | Storage | Discovery | Pros | Cons |
|--------|---------|-----------|------|------|
| **A. Channel metadata** | `ChannelMeta` for `a2a:agent:{id}` | Query channel metadata | Leverages existing `ChannelStore` | Agent Cards are richer than `ChannelMeta` (which only has name, owner, visibility) |
| **B. Messages in `_system:registry`** | Message with `msg_type="a2a_agent_card"` | Query `_system:registry` | "Everything is a message." Consistent with existing agent registration. | Need periodic refresh; cards get stale |
| **C. Dedicated `AgentRegistry`** | In-memory + optional persistence | API on the bridge component | Rich data model, fast lookup by skill | New component outside the message model |

#### Resolution: Option B (Messages) + In-Memory Cache

Store Agent Cards as messages in `_system:registry` with `msg_type="a2a_agent_card"` and the full Agent Card JSON as payload. The bridge maintains an in-memory cache (refreshed on subscription notification or periodic poll) for fast skill-based lookup. This follows the existing pattern (agent registration already uses `_system:registry`) and keeps "everything is a message."

```python
# Registering an A2A agent in Mansio
bus.publish(
    channel="_system:registry",
    sender="_bridge",
    msg_type="a2a_agent_card",
    payload=json.dumps(agent_card),
    metadata={
        "agent_url": "http://translator:41242",
        "skills": ["translate", "detect_language"],
        "protocols": ["a2a/1.0"],
    },
)
```

### 3.5 How to Handle MCP's 1:1 Topology When Mansio Is N:M?

MCP is inherently 1:1: one client connects to one server via stdio or HTTP. Mansio is N:M: many agents publish to and subscribe from many channels. Bridging these topologies requires a fan-out/fan-in adapter.

**The problem:** When an MCP client calls `tools/call` with `name="translate"`, which of the N agents capable of translation should handle it?

**Options:**

| Option | Mechanism | Pros | Cons |
|--------|-----------|------|------|
| **A. Queue semantics** | Publish as queue message; first agent to `queue_claim()` handles it | Natural load distribution; exactly-once | Caller must poll for result; adds latency |
| **B. Direct routing** | Bridge picks the best agent based on skill match + availability | Low latency; deterministic | Bridge becomes a single point of routing logic |
| **C. Channel subscription** | Publish to a topic channel; all capable agents see it | Simple fan-out; agents self-select | Multiple agents might respond; no exactly-once |

#### Resolution: Option A (Queue Semantics) for Tasks, Option C for Notifications

For tool calls and task submissions (which expect a single response), use queue semantics. This maps naturally to A2A's "one agent handles one task" model and Mansio's existing `queue_claim`/`queue_ack` API.

For informational messages (A2A streaming updates, status changes), use regular pub/sub on topic channels.

---

## 4. Proposed Architecture

### 4.1 Component Overview

```
                           ┌─────────────────────────────────────────┐
                           │             MansioServer                │
                           │                                         │
  A2A Agent ─── HTTP ───►  │  ┌──────────────┐   ┌──────────────┐   │
                           │  │ A2AFrontend   │   │ HttpFrontend │   │
  A2A Agent ─── HTTP ───►  │  │ (inbound A2A) │   │ (REST + SSE) │   │
                           │  └──────┬───────┘   └──────┬───────┘   │
                           │         │                   │           │
                           │         ▼                   ▼           │
                           │  ┌──────────────────────────────────┐   │
                           │  │              Bus                 │   │
                           │  │  publish / query / subscribe /   │   │
                           │  │  queue_claim / queue_ack         │   │
                           │  └──────────────────────────────────┘   │
                           │         │                   ▲           │
                           │         ▼                   │           │
                           │  ┌──────────────┐   ┌──────────────┐   │
                           │  │ A2AOutbound   │   │  MCP Server  │   │
                           │  │ (client)      │   │  (stdio/SSE) │   │
                           │  └──────┬───────┘   └──────────────┘   │
                           │         │                               │
                           └─────────┼───────────────────────────────┘
                                     │
                                     ▼
                              External A2A Agents
```

### 4.2 Core Protocols and Classes

```python
# mansio/src/mansio/bridge/__init__.py

from __future__ import annotations
from typing import Protocol, runtime_checkable


@runtime_checkable
class ProtocolAdapter(Protocol):
    """Translates between an external agent protocol and Mansio Messages.
    
    Each adapter handles one external protocol (A2A, MCP, ACP, etc.).
    Adapters are bidirectional: they can translate inbound messages
    (external → Mansio) and outbound messages (Mansio → external).
    """

    @property
    def protocol_name(self) -> str:
        """Identifier for this protocol (e.g., 'a2a', 'mcp')."""
        ...

    def translate_inbound(self, raw: dict) -> InboundMessage:
        """Convert an external protocol message to Mansio's canonical form.
        
        Args:
            raw: The external message in its native format.
            
        Returns:
            InboundMessage with channel, sender, msg_type, payload,
            metadata, and optional queue flag.
        """
        ...

    def translate_outbound(self, message: Message, target: str) -> dict:
        """Convert a Mansio Message to the external protocol's format.
        
        Args:
            message: The Mansio message to translate.
            target: The external agent/endpoint to send to.
            
        Returns:
            Dict in the external protocol's wire format.
        """
        ...
```

```python
# mansio/src/mansio/bridge/types.py

from __future__ import annotations
from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class InboundMessage:
    """Canonical form for a message arriving from an external protocol.
    
    This is the output of ProtocolAdapter.translate_inbound().
    The ProtocolBridge uses this to call bus.publish().
    """
    channel: str
    sender: str
    msg_type: str
    payload: str
    metadata: dict | None = None
    queue: bool = False
    parent_id: str | None = None
    intent: str | None = None


@dataclass(frozen=True, slots=True)
class AgentRegistration:
    """An external agent registered with the bridge."""
    agent_id: str           # Mansio-side identifier
    protocol: str           # "a2a", "mcp", etc.
    endpoint_url: str       # Where to reach the agent
    skills: list[str]       # Capabilities / tool names
    card_json: dict | None = None  # Full Agent Card (A2A)
    metadata: dict = field(default_factory=dict)
```

### 4.3 A2A Protocol Adapter

```python
# mansio/src/mansio/bridge/a2a_adapter.py

from __future__ import annotations
import json
from mansio.types import Message
from mansio.bridge.types import InboundMessage


class A2AAdapter:
    """Translates between A2A task messages and Mansio Messages.
    
    Inbound (A2A → Mansio):
        - A2A task submission → queue message on a2a:tasks:{skill_id}
        - A2A task cancelation → message with msg_type="a2a.cancel"
        
    Outbound (Mansio → A2A):
        - Mansio queue_ack → A2A task completion response
        - Mansio message → A2A task status update
    """

    @property
    def protocol_name(self) -> str:
        return "a2a"

    def translate_inbound(self, raw: dict) -> InboundMessage:
        """Convert an A2A JSON-RPC request to an InboundMessage.
        
        Maps A2A concepts to Mansio:
            A2A method                  → Mansio operation
            ─────────────────────────────────────────────
            tasks/send                  → bus.publish(queue=True)
            tasks/sendSubscribe         → bus.publish(queue=True) + subscribe
            tasks/get                   → bus.query()
            tasks/cancel                → bus.publish(msg_type="a2a.cancel")
        """
        method = raw.get("method", "")
        params = raw.get("params", {})

        if method == "tasks/send":
            return self._translate_task_send(params)
        elif method == "tasks/cancel":
            return self._translate_task_cancel(params)
        else:
            raise ValueError(f"Unsupported A2A method: {method}")

    def _translate_task_send(self, params: dict) -> InboundMessage:
        """Translate A2A tasks/send to a Mansio queue message."""
        message = params.get("message", {})
        parts = message.get("parts", [])
        
        # Extract text from TextParts, preserve DataParts/FileParts in metadata
        text_parts = []
        data_parts = []
        for part in parts:
            if "text" in part:
                text_parts.append(part["text"])
            else:
                data_parts.append(part)

        # Determine the target channel from skill_id or agent_id
        skill_id = params.get("skill_id", "general")
        channel = f"a2a:tasks:{skill_id}"

        return InboundMessage(
            channel=channel,
            sender=params.get("source_agent_id", "unknown"),
            msg_type="a2a.task",
            payload="\n".join(text_parts) if text_parts else json.dumps(parts),
            metadata={
                "a2a_task_id": params.get("id"),
                "a2a_session_id": params.get("sessionId"),
                "a2a_skill_id": skill_id,
                "a2a_data_parts": data_parts if data_parts else None,
                "a2a_original_params": params,
            },
            queue=True,  # Task submissions use queue semantics
            intent="REQUIRES_RESPONSE",
        )

    def _translate_task_cancel(self, params: dict) -> InboundMessage:
        """Translate A2A tasks/cancel to a Mansio message."""
        return InboundMessage(
            channel=f"_system:a2a:cancel",
            sender=params.get("source_agent_id", "unknown"),
            msg_type="a2a.cancel",
            payload=json.dumps({"task_id": params.get("id")}),
            metadata={"a2a_task_id": params.get("id")},
        )

    def translate_outbound(self, message: Message, target: str) -> dict:
        """Convert a Mansio Message to an A2A task response.
        
        Used when a Mansio agent completes a task that originated
        from an A2A submission.
        """
        a2a_task_id = (message.metadata or {}).get("a2a_task_id")
        
        return {
            "jsonrpc": "2.0",
            "result": {
                "id": a2a_task_id or message.id,
                "status": {
                    "state": "completed",
                    "message": {
                        "role": "agent",
                        "parts": [{"text": message.payload}],
                    },
                },
                "artifacts": [
                    {
                        "parts": [{"text": message.payload}],
                        "metadata": message.metadata,
                    }
                ],
            },
        }
```

### 4.4 A2A Frontend (Inbound)

```python
# mansio/src/mansio/frontends/a2a.py

from __future__ import annotations
import json
from typing import TYPE_CHECKING

from mansio._vendor.httpserver import App, JSONResponse, Response
from mansio.bridge.a2a_adapter import A2AAdapter
from mansio.bridge.types import AgentRegistration

if TYPE_CHECKING:
    from mansio.bus import Bus


class A2AFrontend:
    """Inbound A2A frontend — accepts A2A JSON-RPC requests.
    
    Exposes:
        POST /                       — A2A JSON-RPC endpoint
        GET  /.well-known/agent.json — Agent Card for this Mansio instance
        
    Maps incoming A2A tasks to Mansio messages via A2AAdapter.
    """

    def __init__(
        self,
        host: str = "0.0.0.0",
        port: int = 8742,
        *,
        agent_name: str = "mansio-bridge",
        agent_description: str = "Mansio Protocol Bridge",
        skills: list[dict] | None = None,
    ) -> None:
        self._host = host
        self._port = port
        self._bus: Bus | None = None
        self._adapter = A2AAdapter()
        self._app = App()
        self._agent_name = agent_name
        self._agent_description = agent_description
        self._skills = skills or []
        self._setup_routes()

    def attach(self, bus: Bus) -> None:
        if self._bus is not None:
            raise RuntimeError("Frontend already attached to a bus")
        self._bus = bus

    def serve_forever(self) -> None:
        if self._bus is None:
            raise RuntimeError("Must call attach(bus) before serve_forever()")
        self._app.run(host=self._host, port=self._port)

    def shutdown(self) -> None:
        self._app.shutdown()

    @property
    def address(self) -> tuple[str, int]:
        return (self._host, self._port)

    def _setup_routes(self) -> None:
        @self._app.route("POST", "/")
        async def handle_jsonrpc(request):
            body = await request.json()
            return await self._process_a2a_request(body)

        @self._app.route("GET", "/.well-known/agent.json")
        async def agent_card(request):
            return JSONResponse(self._build_agent_card())

    async def _process_a2a_request(self, body: dict) -> JSONResponse:
        """Process an A2A JSON-RPC request."""
        req_id = body.get("id")
        method = body.get("method", "")

        try:
            if method in ("tasks/send", "tasks/sendSubscribe"):
                inbound = self._adapter.translate_inbound(body)
                msg_id = self._bus.publish(
                    channel=inbound.channel,
                    sender=inbound.sender,
                    msg_type=inbound.msg_type,
                    payload=inbound.payload,
                    metadata=inbound.metadata,
                    queue=inbound.queue,
                    intent=inbound.intent,
                )
                # Store task-to-message mapping for later result retrieval
                task_id = (inbound.metadata or {}).get("a2a_task_id", msg_id)
                return JSONResponse({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "id": task_id,
                        "status": {"state": "submitted"},
                    },
                })

            elif method == "tasks/get":
                return await self._handle_task_get(body, req_id)

            elif method == "tasks/cancel":
                inbound = self._adapter.translate_inbound(body)
                self._bus.publish(
                    channel=inbound.channel,
                    sender=inbound.sender,
                    msg_type=inbound.msg_type,
                    payload=inbound.payload,
                    metadata=inbound.metadata,
                )
                return JSONResponse({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"id": body["params"]["id"], "status": {"state": "canceled"}},
                })

            else:
                return JSONResponse({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Unknown method: {method}"},
                })

        except Exception as exc:
            return JSONResponse({
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32603, "message": str(exc)},
            })

    def _build_agent_card(self) -> dict:
        """Build the A2A Agent Card for this Mansio instance."""
        return {
            "name": self._agent_name,
            "description": self._agent_description,
            "url": f"http://{self._host}:{self._port}",
            "version": "1.0",
            "capabilities": {
                "streaming": False,
                "pushNotifications": False,
            },
            "skills": self._skills,
            "defaultInputModes": ["text"],
            "defaultOutputModes": ["text"],
        }
```

### 4.5 Message Flow Diagrams

#### Flow 1: A2A Agent Submits Task → Mansio Agent Processes It

```
A2A Client                A2AFrontend           Bus              Mansio Agent
    │                         │                    │                   │
    │  POST / (tasks/send)    │                    │                   │
    │ ───────────────────────►│                    │                   │
    │                         │  translate_inbound │                   │
    │                         │  ──────────────►   │                   │
    │                         │                    │                   │
    │                         │  bus.publish(      │                   │
    │                         │    channel="a2a:tasks:translate",      │
    │                         │    queue=True)      │                   │
    │                         │  ──────────────►   │                   │
    │                         │                    │                   │
    │  {"status":"submitted"} │                    │                   │
    │ ◄───────────────────────│                    │                   │
    │                         │                    │                   │
    │                         │                    │  queue_claim()    │
    │                         │                    │ ◄────────────────│
    │                         │                    │  → ClaimResult   │
    │                         │                    │ ─────────────────►│
    │                         │                    │                   │
    │                         │                    │  (process task)   │
    │                         │                    │                   │
    │                         │                    │  bus.publish(     │
    │                         │                    │    reply with     │
    │                         │                    │    parent_id)     │
    │                         │                    │ ◄────────────────│
    │                         │                    │                   │
    │                         │                    │  queue_ack()      │
    │                         │                    │ ◄────────────────│
    │                         │                    │                   │
    │  GET tasks/get          │                    │                   │
    │ ───────────────────────►│                    │                   │
    │                         │  query reply msg   │                   │
    │                         │  ──────────────►   │                   │
    │                         │  translate_outbound│                   │
    │                         │                    │                   │
    │  {"status":"completed"} │                    │                   │
    │ ◄───────────────────────│                    │                   │
```

#### Flow 2: MCP Client Invokes A2A Agent via Mansio

```
MCP Client        MCP Server         Bus          Bridge Watcher    A2A Agent
(Claude)          (mansio_mcp)                    (outbound)        (external)
    │                 │                │               │                │
    │ tools/call      │                │               │                │
    │ "translate"     │                │               │                │
    │ ─────────────►  │                │               │                │
    │                 │ bus.publish(   │               │                │
    │                 │   queue=True)  │               │                │
    │                 │ ─────────────► │               │                │
    │                 │                │               │                │
    │                 │                │  subscribe()  │                │
    │                 │                │  notification │                │
    │                 │                │ ─────────────►│                │
    │                 │                │               │                │
    │                 │                │               │  POST /        │
    │                 │                │               │  (tasks/send)  │
    │                 │                │               │ ──────────────►│
    │                 │                │               │                │
    │                 │                │               │  task result   │
    │                 │                │               │ ◄──────────────│
    │                 │                │               │                │
    │                 │                │  bus.publish(  │                │
    │                 │                │    reply)      │                │
    │                 │                │ ◄─────────────│                │
    │                 │                │               │                │
    │                 │  query reply   │               │                │
    │                 │ ◄──────────────│               │                │
    │  tool result    │                │               │                │
    │ ◄───────────────│                │               │                │
```

### 4.6 Channel Conventions

The bridge introduces new channel prefixes:

| Channel Pattern | Purpose | Visibility | Queue? |
|----------------|---------|------------|--------|
| `a2a:tasks:{skill_id}` | Inbound A2A tasks routed by skill | Public | Yes |
| `a2a:results:{task_id}` | Completed task results | Private | No |
| `a2a:stream:{task_id}` | Streaming updates for a task | Private | No |
| `_system:a2a:cancel` | Task cancellation requests | System | No |
| `_system:registry` (existing) | Agent Card registrations | System | No |

### 4.7 Integration Points with Existing Code

| Component | Integration | Changes Required |
|-----------|------------|-----------------|
| `Bus` | `A2AFrontend` calls `bus.publish()`, `bus.query()`, `bus.queue_claim()` | None — uses existing API |
| `Bus._ensure_sugar_channel()` | Add `a2a:` prefix handling for auto-creation | Small addition to sugar channel logic |
| `MansioServer` | `server.add_frontend(A2AFrontend(...))` | None — uses existing `Frontend` protocol |
| `_system:registry` | Bridge writes Agent Cards as `msg_type="a2a_agent_card"` | None — uses existing channel |
| `MCP server` | New tools: `mansio_a2a_register`, `mansio_a2a_invoke` | New tool definitions in `mcp.py` |
| `types.py` | No changes — `Message` dataclass is sufficient | None |
| `protocols.py` | No changes — `Backend` protocol is sufficient | None |
| `FederationLink` | Bridge can coexist; federated instances can each run bridges | None |

---

## 5. Scope and Phases

### Phase 1 — MVP: Inbound A2A Gateway

**Goal:** External A2A agents can submit tasks to Mansio. Mansio-native agents process them using existing queue semantics.

**Deliverables:**
- `A2AAdapter` — translates A2A tasks/send to Mansio messages
- `A2AFrontend` — HTTP server implementing A2A JSON-RPC endpoint + Agent Card
- `a2a:` channel prefix with auto-creation in `Bus._ensure_sugar_channel()`
- Agent Card registration in `_system:registry`
- Integration test: A2A client → A2AFrontend → Bus → queue_claim → response

**Not included:**
- Outbound A2A (Mansio → external A2A agents)
- MCP-to-A2A routing (MCP client invoking A2A agents)
- Streaming (SSE/sendSubscribe)
- Agent Card discovery (fetching cards from external agents)

**Estimated scope:** ~800 LOC (adapter + frontend + tests)

### Phase 2 — Outbound A2A + MCP Tools

**Goal:** Mansio agents can delegate tasks to external A2A agents. MCP clients get new tools for A2A interaction.

**Deliverables:**
- `A2AOutboundClient` — sends tasks to external A2A agents, polls for results
- Bridge watcher — subscribes to outbound channels, routes to external agents
- Agent Card fetcher — discovers external agents via `/.well-known/agent.json`
- New MCP tools: `mansio_a2a_register`, `mansio_a2a_list`, `mansio_a2a_invoke`
- Health monitoring for registered external agents

### Phase 3 — Streaming and Advanced Features

**Goal:** Full A2A spec compliance, including streaming and push notifications.

**Deliverables:**
- A2A `tasks/sendSubscribe` → SSE streaming bridge
- A2A push notification support via Mansio SSE subscriptions
- Multi-part message handling (DataPart, FilePart → attachment metadata)
- A2A artifact support (binary content bridging)
- Skill-based routing: bridge auto-selects target agent based on skill match

### Phase 4 — Multi-Protocol Bridge Framework

**Goal:** Generalize the bridge to support additional protocols beyond A2A.

**Deliverables:**
- `ProtocolAdapter` protocol formalized and documented
- ACP (Agent Communication Protocol) adapter
- Generic webhook adapter (for agents that speak only HTTP POST/GET)
- Bridge configuration via YAML (declarative route definitions, Camel-style)
- Admin dashboard integration (bridge status, registered agents, translation metrics)

### Decision Log

| Decision | Choice | Rationale |
|----------|--------|-----------|
| D1: Component type | Composite (Frontend + Client) | Bridge needs both inbound server and outbound client capabilities |
| D2: Translation strategy | Semantic with metadata preservation | Produces idiomatic Mansio messages while preserving round-trip fidelity |
| D3: Directionality | Bidirectional, phased | Start gateway-style (inbound) in MVP, add outbound in Phase 2 |
| D4: Agent Card storage | Messages in `_system:registry` | Consistent with "everything is a message"; reuses existing infrastructure |
| D5: MCP 1:1 → N:M mapping | Queue semantics for tasks, pub/sub for notifications | Leverages Mansio's existing queue_claim/ack for exactly-once task processing |
| D6: Channel naming | `a2a:` prefix convention | Follows existing sugar prefix pattern (dm:, notebook:, memory:, broadcast:) |
