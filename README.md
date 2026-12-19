# Mansio v1

Database-first agent communication and coordination. **Under development; not production ready.**

This is the new independent development line. The previous server-centric Mansio v0 code is preserved in [`archive/mansio-v0`](https://github.com/Oaklight/mansio/tree/archive/mansio-v0); its historical development branch `master` remains available for existing PRs and deployments.

## Architectural baseline

- Durable database is the source of truth for messages, task state, leases, cursors, revisions, and ACKs.
- Runtime adapters (leveraging agentabi capabilities) decide when it is safe to wake/inject into a live agent. Notification is a hint, not delivery proof.
- Single-flight inbox delivery, bounded coalescing, idempotency, and task revision/fencing prevent duplicate or stale work.
- Artifact references are independent of the transport and underlying Git/filesystem/object-store storage.
- No mandatory central application write queue or always-on orchestration server; use SQLite locally and validate other backends empirically.

See [MIGRATION.md](MIGRATION.md) for the phased integration gates. No existing v0 implementation has been merged into this branch.

Minimal SQLite WAL mailbox core: `src/mansio_v1/mailbox.py` (Python stdlib only; owner-only files, namespaced schema version); see [docs/mailbox.md](docs/mailbox.md).

Minimal runtime worker and two-agent handoff slice: `src/mansio_v1/worker.py`, `runtime.py`, `envelope.py`, `rosetta.py`, `agentabi_adapter.py`; see [docs/runtime.md](docs/runtime.md).
