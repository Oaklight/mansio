# P0 review — agentabi runtime capability contract and coordination-safety prototype

Date: 2026-12-19
Reviewer: Peng Ding (review branch `v1/p0-review`, v1 mainline `633ee6a`)

## Reviewed revisions

| Area | Commit | Worktree / base | Scope |
| --- | --- | --- | --- |
| P0 runtime (agentabi) | `ccf68c0` `docs(research): add runtime capability audit and typed contract` | `/home/pding/projects/agentabi-wt-runtime-audit-20261218` (base `426be6b`) | 6 files, +763/-2 |
| P0 coordination (mansio) | `2b24f61` `research(coordination): add per-session single-flight inbox drainer prototype` | `/home/pding/projects/mansio-wt-coordination-safety-20261218` (base `c420374`, v0 line) | 17 files, +4419 (isolated under `research/coordination_safety/`) |

No file in either reviewed worktree was modified. No code, schema, client, server, or
production surface was merged into v1 by this review. This branch carries only this review.

## Verdict

- **agentabi `ccf68c0` — accept as research input; interface-compatible; no blocker.**
  The change is additive: new `CapabilityStatus` / `RuntimeCapabilities` types, a new
  `runtime_capabilities` module, package re-exports, a research document, and 26 tests.
  No existing public symbol changed. The typed table matches the audit table row for row.
  Findings are evidence/documentation quality (L-3, L-4), not breaking API.
- **coordination `2b24f61` — keep in `research/`; not ready for wiring or promotion.**
  All 48 deterministic tests pass and the core SQLite transaction model is sound, but
  three high-severity safety gaps remain in the stated P0 invariants (bridge message loss
  on backpressure, wake lost between emission and confirm, unfenced consumer ACK after
  delivery takeover), plus three medium gaps (bounds, group barrier, v1 interface).
  MIGRATION.md gate 2 requires randomized/adversarial evidence and minimal implementation
  before merge; these findings block promotion through that gate, not the research record.

## Verification evidence

Commands were run on 2026-12-19 in the reviewed worktrees with no model calls. Status:
`已验证` for the checks below; no live provider/integration probes were run.

| Command | Result |
| --- | --- |
| agentabi: `PYTHONPATH=src python -m pytest tests/test_runtime_capabilities.py -q` | 26 passed (0.15 s) |
| agentabi: `PYTHONPATH=src python -m pytest tests/providers/test_claude_sdk.py tests/providers/test_codex_sdk.py tests/peers/test_agy_peer.py tests/peers/test_opencode_peer.py tests/acp/test_codex_app_server.py -q` | 68 passed (20.60 s) |
| agentabi: `PYTHONPATH=src python -m pytest tests -q --ignore=tests/integration` | 976 passed, 1 skipped, 8 warnings (161.46 s) |
| coordination: `python -m pytest research/coordination_safety/tests -q` | 48 passed (2.26 s) |

Focused repros for the findings below were run from a scratch script outside both
worktrees. Their observed outputs are quoted in each finding. These repros are
`已验证` for the listed scenario only; they are not added to either reviewed branch.

## Severity-ranked findings

Severity reflects impact on the P0 safety invariants and merge readiness.

### High

#### H-1 — Bridge loses messages on backpressure (coordination, `bridge.py:68-88`)

`MansioInboxBridge.ingest_poll` calls `AgentDelivery.poll_batch`, which advances the
at-most-once pull subscription **before** `store.enqueue` runs. If `enqueue` raises
`Backpressure` on a message in the returned page, that message and the rest of the page
are already past the subscription cursor and are absent from the durable inbox.

- Repro (`max_pending=1`, three messages from another sender, one call):
  `raised: queue_full`; `inbox ids: ['m1']`; `cursor: m3`. Messages `m2` and `m3` are
  lost from both the cursor and the inbox.
- DESIGN.md §15 already discloses this window, but the bridge is the only shipped
  ingestion path in the prototype, so any use of it violates "no message loss under
  backpressure".
- Gate: make the pull cursor and enqueue transactional in one store (or pre-reserve
  inbox headroom before polling and prove it under concurrent enqueue), and add the
  backpressure-partial-page test.

#### H-2 — Wake is lost for work arriving between emission and confirm; no wake lease renewal (coordination, `store.py:1262-1302`, `1190-1260`)

`claim_wake` leaves `wake_dirty=1` until `confirm_wake`, and `confirm_wake` clears
`wake_dirty=0` unconditionally. The emit happens between claim and confirm. A message
enqueued after that emission but before confirm is treated as covered, even though the
wake was already sent. There is also no `renew_wake`; an emission slower than
`wake_lease_ms` lets a second actor take over and emit a duplicate wake.

- Repro: enqueue `m1`; `claim_wake`; (wake emitted); enqueue `m2`; `confirm_wake`;
  result: `pending=2`, `wake_dirty=False`, next `claim_wake` returns `None`. `m2` stays
  pending with no wake scheduled.
- The existing test `test_wake_arriving_between_claim_and_confirm_is_covered` assumes
  the wake is emitted after `m2` arrives; it does not model emission before arrival.
- Gate: record the covered sequence/revision at emission boundary and clear
  `wake_dirty` only when no newer enqueue is outstanding (or keep dirty and re-arm);
  define lease expiry/renewal for slow emission; add late-arrival and slow-emission
  tests.

#### H-3 — Consumer processed/ACK is not fenced after delivery lease takeover (coordination, `store.py:978-1037`, `1041-1187`)

`mark_processed`, `ack_message`, and `ack_delivery` key only on `delivery_id` /
`message_id`; they do not check the delivery's `owner_generation`, a lease, or a fence
token. After a delivery lease expires and a new drainer recovers and redelivers the
message, the stale consumer can still ACK the new delivery's row.

- Repro (delivery lease 100 ms): deliver `m1` as `D1`; advance past lease; take over and
  deliver `D2`; call `mark_processed(D1)` (returns `processed=0, total=0`) then
  `ack_message("m1")` → `already_acked=False`, stage becomes `acked` while owned by
  `D2`.
- Impact includes barriers: a stale ACK can complete a broadcast member (M-2) and let a
  dependent task proceed without the current owner's completion.
- Gate: require delivery owner/generation (or a delivery lease token) on processed/ACK
  mutations, reject stale tokens, and test the stale-consumer-after-takeover path.

### Medium

#### M-1 — Backpressure bounds exclude delivered backlog and non-payload bytes (coordination, `store.py:434-457`, `856-976`)

`max_pending` / `max_pending_bytes` count only `state='pending'` rows and only
`payload` bytes. Two consequences:

1. Metadata is stored and returned but unbounded: with `max_pending_bytes=50`, a message
   with `payload="x"` and `metadata={"blob": "a"*10000}` is accepted (observed metadata
   JSON 10012 bytes).
2. Repeated `collect()` calls move pending rows to `delivered` while new arrivals keep
   passing `max_pending`; overlapping unprocessed deliveries accumulate without a bound.
   Repro (`max_pending=2`, `max_batch=1`): after two unprocessed collects and a third
   enqueue, counts are `delivered=2, pending=1` with total 3.

- Gate: bound whole-row bytes (including metadata) and bound outstanding delivered /
  unacked rows (or document and test the intended cap). Keep the doubling behavior
  visible in tests.

#### M-2 — Group broadcast barrier has no terminal-failure path; dead member blocks forever (coordination, `store.py:1636-1793`)

`BroadcastStatus.complete` requires every member `acked`. A superseded member blocks the
barrier forever (already listed in DESIGN.md §15). A **dead-lettered** member does the
same and is not listed in §15: with `max_delivery_attempts=1`, deliver `bm` to both
recipients, let Bob's delivery lease expire so takeover dead-letters it, ACK Alice's copy
→ members `[alice: acked, bob: dead]`, `complete=False`. Any task depending on
`broadcast:<id>` is permanently blocked. There is also no bound on recipient count per
broadcast.

- Gate: define a terminal cancellation/waiver transition (or reject superseding a
  broadcast copy and expose dead-member failure to dependents), add dead-member and
  dependency-release tests, and bound or document fanout size.

#### M-3 — v1 interface boundary is not defined; prototype targets v0 modules (coordination)

`research/coordination_safety` imports `mansio_core.types.Message` and
`mansio_client.delivery.AgentDelivery` from the v0 tree (base `c420374`), and the bridge
depends on the v0 at-most-once pull API. The v1 mainline at `633ee6a` has neither
package. The prototype also uses `CREATE TABLE IF NOT EXISTS` with no schema version and
is single-host SQLite only.

- Per MIGRATION.md, v0 modules must not be merged wholesale into v1. Promotion requires
  a narrow adapter to v1 contracts/database, schema versioning/migration, and a
  compatibility note; the bridge cannot be carried over as-is.

### Low / informational

- **L-1 — Same-owner lease sharing (`store.py:742-813`).** `acquire_drainer` treats a
  live lease with the same `owner` string as re-entrant and returns the same generation,
  so two live processes sharing an owner token both pass single-flight. Document that
  `owner` must be a unique per-process token (or add a nonce). Not exercised by tests.
- **L-2 — Broadcast replay/collision semantics.** Replaying a `broadcast_id` with
  different recipients or message silently returns the existing status and `results=()`;
  duplicate `message_id` reuse reports the pre-existing inbox row's stage. Standard
  idempotency-key behavior, but callers cannot detect key misuse.
- **L-3 — agentabi audit references are not repository-relative (agentabi
  `research/runtime_capability_audit_2026-12-18.md`).** Evidence cites the absolute host
  path `/home/pding/projects/mansio/examples/adapters` and Mansio docs; `hooks=verified`
  entries rely on external live probes, and the Pi extension bridge is live-verified in
  Mansio while `pi_native` hooks is `theoretical`. Replace absolute paths with
  commit-pinned references, state the cross-repo evidence policy, and recheck the Pi
  classification. Version drift is already disclosed.
- **L-4 — agentabi key naming.** `RUNTIME_CAPABILITIES` uses `agy_native` while
  `SETTINGS_SPECS` uses `agy`; peers use `{backend}_peer`. The additive API is
  compatibility-safe, but a caller passing a provider name gets `KeyError` for agy.
  Document the mapping (the tests already encode it) and keep `RUNTIME_CAPABILITIES`
  read-only by convention (helpers return shallow copies, verified).
- **L-5 — Accepted documented limits.** No retention/cleanup, fixed-window rate limiting,
  monotonic-clock assumption, processed-but-unacked in doubt, crash-after-emit duplicate
  wake, and no auth are disclosed in DESIGN.md §15; they remain acceptable only for a
  research prototype.

## Positive verification notes

- agentabi: `__all__` and `types/ir` exports are updated consistently; all 15 audited
  runtime keys are covered against `SETTINGS_SPECS` and `peers.broker.BACKENDS`; the
  status table in `runtime_capabilities.py` matches the markdown matrix exactly; full
  non-integration suite is green.
- coordination: deterministic tests cover bounded coalescing and snapshot
  revision/cursor/max-batch, quiet window plus max wait, single-flight lease takeover and
  fencing, duplicate/in-flight wake claim exclusion, crash/restart requeue and
  dead-letter, task revision/fence/supersession and dependency barriers, backpressure /
  rate / causal budgets, atomic broadcast rollback, parallel per-session broadcast
  drains, and the delivered/processed/ACK state separation. Transactional structure
  (`BEGIN IMMEDIATE`, separate connections/threads) is appropriate for the prototype.

## Minimal merge gate

1. **This review PR:** merge only this review document into `main`. Do not merge
   `ccf68c0`, `2b24f61`, or any production path as part of this PR.
2. **agentabi P0 runtime gate:** use `ccf68c0` as research input only. Before v1 depends
   on the table, correct the evidence references/policy (L-3) and document the key
   mapping (L-4); keep the additive API unchanged; pin runtime versions when adopting
   statuses. No runtime dependency is added to v1 now.
3. **coordination P0 promotion gate (all required before any wiring):**
   - H-1 bridge cursor/enqueue atomicity or headroom reservation, with a
     backpressure-partial-page regression test.
   - H-2 wake coverage boundary at emission and wake-lease expiry/renewal semantics,
     with late-arrival and slow-emission tests.
   - H-3 owner/generation fencing on processed/ACK, with stale-consumer-after-takeover
     test.
   - M-1 full-row byte bound and outstanding/unacked bound (or explicit cap), with
     tests.
   - M-2 terminal policy for superseded/dead broadcast members and dependent tasks,
     with tests and a fanout bound decision.
   - M-3 narrow v1 adapter with versioned schema/migration; no v0 package imports and
     no wholesale merge; scoped diff, compatibility note, and rollback plan (keep the
     prototype isolated and removable).
   - Green deterministic suite plus the new adversarial tests; no production changes
     until the gate passes.
