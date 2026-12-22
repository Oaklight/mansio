# Bounded objective (predeclared for the model-worker run)

The decomposition is **bounded model-authored**: the harness prescribes the
4-literature + 1-synthesis topology and synthesis dependencies; the worker
model chooses which repositories to study, the task IDs, titles, and prompts.

Conduct a bounded, evidence-based background literature and open-source
architecture review for Mansio v1, a database-first durable multi-agent
coordination layer (SQLite WAL mailbox, leases/fencing/ACK, typed envelopes,
CAS artifacts).

Survey durable coordination mechanisms across open-source systems in these
broad areas: durable execution/workflow engines, message brokers with durable
streams/queues, distributed actor systems, multi-agent/agent-workflow
frameworks, and minimal queues/swarms or agent protocols. Identify and
investigate 4 high-value GitHub repositories/projects (the worker model chooses
the specific repositories, task IDs, titles, and prompts within the bounded
4-literature + 1-synthesis topology; verify canonical repository names,
commits/tags, code paths, and primary URLs). For each, compare execution
model, durable state, claim/lease/ACK, agent membership, dynamic delegation,
dependency graph, crash recovery, multi-host topology, agent communication,
and gaps relevant to Mansio.

Do not fabricate URLs, commits, paths, or dates; fetch and verify primary
sources with Bash curl/git. Produce a synthesis review with a comparison
matrix, verified citations, design lessons for Mansio, Related Work notes, and
explicit evidence limits/gaps.
