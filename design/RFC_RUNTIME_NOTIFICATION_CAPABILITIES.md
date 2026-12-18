# RFC: runtime notification capabilities, wake safe points and budgets, causal revisions, artifact references

Status: **draft for review. Docs only; nothing here is implemented.**
Baseline read: Mansio `master` at `c420374`; agentabi `0.5.0` at `426be6b` (`src/agentabi/peers/*.py`).
All behavior below was read from source, not executed, unless a row cites existing live evidence.

## 1. Scope and non-goals

In scope: a shared vocabulary and four rules for notifying a running agent: which capabilities a runtime has, where a notification may land (safe points), how many may land (budgets), how a later message corrects an earlier one (causal revisions), and how a large result is referred to (artifact references).

Non-goals:

- No server change: no route, table, `_system:*` channel, or MCP tool. The 14-tool contract is unchanged.
- No new runtime dependency. `mansio-client` must not import agentabi (it depends on `mansio-core` only).
- No artifact store, scheduler, or worker in Mansio (`design/RESOURCE_BRIDGE.md` already excludes them).
- No promotion of any runtime to `verified` without a live probe (see section 8).

## 2. What already exists

| Piece | Where | Fact |
| --- | --- | --- |
| Per-runtime capability data | `agent/config.py` `RuntimeManifest`, `MANIFESTS` | Frozen fields `tier_support`, `wake`, `wake_driver`, `min_cli_version`, `degradation`. `agent/wake.py` defines `WakeStatus` (`verified` / `experimental` / `unsupported`), `WakePath` and `WAKE_PRIORITY`. |
| Tiers | `agent/tier.py` | `steer` (full text, 8000 chars), `aside` (preview, 400 chars), `nextTurn` (pointer, 0 chars). An unsupported tier degrades to `nextTurn`; a host without a mid-turn primitive is never called `steer`. |
| Wake drivers | `agent/wake_drivers/*` | One attempt, no retry. A driver result uses a different `WakeStatus` (`wake_drivers/base.py`: `enqueued` / `processed` / `failed`; not the capability status above). `enqueued` is not `processed`: an ACK is not evidence a turn started. |
| Single watcher | `agent/watch.py` | One non-blocking file lock per `(user, session)`; exit 2 wakes, exit 3 means another watcher holds the lock; message ids dedupe. |
| Evidence matrix | `docs/AGENT_COMM_MATRIX.md`, `design/COORDINATOR_WAKEUP.md`, `docs/WAKE_PROBE_CONTRACT.md` | Per-CLI table with ACK strength, live-evidence dates, and rows marked unverified. |
| Advisory loop hint | `mansio_client/loop.py` | In-process, per client, counts its own sends; drops and delays nothing. |
| Message causality fields | `mansio_core/types.py` `Message` | `parent_id`, `thread_id`, `intent`, free `metadata`; ids are time-ordered UUID v7. No revision field. |
| Result references | `design/RESOURCE_BRIDGE.md` | `result_ref` is an opaque string; recommended forms `message:<id>`, `board:<project>/<entry>`, `artifact:<https-uri>`. |

Correction to an earlier internal note: a machine-readable capability table already exists in code, so this RFC does not propose creating one. It proposes extending the vocabulary and closing the gaps in sections 4 to 6.

## 3. Capability matrix: one missing axis, attachment mode

agentabi drives a CLI it **owns** (hosted peer, stdin or RPC). Mansio's hooks wake a CLI the user **owns** (attached). The same CLI can differ between the two, which explains rows that look contradictory:

| Runtime | Attached, per `MANIFESTS` (`tier_support`, `wake`) | Hosted, per agentabi peer source |
| --- | --- | --- |
| Claude Code | `aside`, `nextTurn`; `hook_rearm` (no native steer) | `send` while a turn runs writes a user message to stdin and steers that turn; `interrupt` is a control message; acceptance means written to stdin only (`peers/claude.py`). |
| Codex | `steer`, `aside`, `nextTurn`; `hook_rearm` | `turn/start` when idle; `turn/steer` with `expectedTurnId` when busy; `turn/interrupt`; the steer is acknowledged by the app-server; busy with no turn id yet raises `PeerBusy` (`peers/codex.py`). |
| opencode | `aside`, `nextTurn`; `hook_rearm` | `POST /api/session/{id}/prompt` with `delivery: "steer"` returns an admitted message id; `POST .../interrupt`; completion is detected by polling because the event stream closes after a steer in 1.19.0 (`peers/opencode.py`). |
| agy | `aside`, `nextTurn`; `hook_rearm` | A busy peer **refuses** `send` (`PeerBusy`): a second `user` event would queue as a new turn. `steer` is unavailable. `interrupt` is ignored between steps (measured on agy 1.5.5) (`peers/agy.py`). |
| pi | `steer`, `nextTurn`; `native_turn` | `prompt` when idle, `steer` when running, `abort`; the run ends at `agent_settled` (`peers/pi.py`). |

agentabi declares no capability table: capability is encoded as behavior (`PeerBusy`, `SendMode`, `PeerStatus`). So the mapping above is a reading of source, and each hosted cell needs a probe before it is treated as evidence.

**Proposal 3.1.** Add an `attach` dimension (`attached` | `hosted`) to the vocabulary in `docs/AGENT_COMM_MATRIX.md`. Do not add a hosted row to `MANIFESTS`, because the installer manages attached runtimes only. A hosted supervisor is the candidate for runtimes whose attached wake is turn-boundary only (agy, per `design/OPENCODE_AGY_WAKE_RESULT.md`). It stays `experimental` until it passes the existing probe.

**Proposal 3.2.** `docs/AGENT_COMM_MATRIX.md` already has an ACK-strength column, in free text. Fix a closed vocabulary for it and use it for hosted cells too: `written` (stdin), `admitted` (server returned an id), `turn-started`, `processed`.

## 4. Safe points

A safe point is a moment when the runtime can accept text without corrupting its own state.

| Point | Meaning | Tier that may use it |
| --- | --- | --- |
| S0 idle | Between turns, session alive | `nextTurn`, or a wake that starts a turn |
| S1 turn boundary | A Stop-type hook or turn-complete event | `aside`, `nextTurn` |
| S2 mid-turn primitive | A host call that admits text into the running turn | `steer` |
| S3 anywhere else | Mid-generation or mid-tool, with no host primitive | never |

Rules:

1. Deliver at the earliest safe point the declared tier supports; never at S3. A runtime lacking S2 gets no `steer` (existing rule, now stated per point).
2. A busy runtime with no S2 and no queue semantics (agy hosted) gets a visible refusal, not a silent queue. agentabi already does this.
3. A turn id guard applies where the host offers one (`expectedTurnId` for Codex): a steer for a turn that already ended is refused, not delivered to the next turn.
4. Which points each runtime offers is a matrix column. Cells with no evidence read `unverified`.

## 5. Budgets and the circuit breaker

Today the watcher dedupes by message id and holds one lock, but nothing bounds how many wakes or injected characters a session receives. `LoopSuspected` sees only one client's own sends and is advisory.

Proposal (client-side only, local to the host):

| Budget | Unit | Initial value (to tune) |
| --- | --- | --- |
| Wakes per session | count per 10 min | 6 |
| Steer injections per turn | count | 2 |
| Injected characters per session | chars per 10 min | 4 x `MAX_STEER_CHARS` |

- **Exhaustion degrades, it does not drop the message.** The wake becomes a `nextTurn` pointer that carries the message id, and the message stays readable through a cursor-free read (`mansio_read`) or query. Cursor behavior is **not decided here**: today's watcher is deliberately at-most-once and consumes the cursor (`watch.py` `skip_backlog`), so "unread" would be false unless the watcher is changed. Whether a pointer-only wake advances the cursor is an owner decision (section 5 open list); the tests in section 8 pin whichever is chosen.
- **Breaker.** closed, then open after the budget is spent, then half-open after a cool-down (one trial wake). Opening emits exactly one visible warning in the next wake block or watcher stderr.
- **State.** One owner-only file per `(user, session)` in the directory that already holds watcher locks. Corrupt or unreadable state fails to the conservative side (pointer only), never to unlimited wakes.
- **Reset.** An explicit operator action. A breaker that re-arms itself on a timer alone would let a slow loop continue.
- **Cross-agent loops** (A wakes B wakes A) are not visible to a per-client counter. Section 6 adds a causal hop counter for that case. Both are advisory for a sender that ignores them; the receiver's budget is the actual bound.

Open: the numbers; whether a pointer-only wake advances the cursor; whether budgets differ per runtime; whether the breaker state should also be shown by `mansio-agent doctor`.

## 6. Causal revision handling

Problem: M1 ("do X") wakes an agent; before it acts, the sender sends M2 ("actually Y") or retracts M1. Ordering by timestamp is not causality: ids are time-ordered on one bus, but that is arrival order, not happens-before across senders.

Proposal, conventions only (no server field):

- `revises: <message_id>` in message metadata marks a correction or retraction of an earlier message from the same sender and thread; a message with `retracts: true` retracts. Its body must be non-empty, because publish rejects an empty or whitespace-only payload (`parsers.py` payload check); a short fixed text such as the retracted id is enough.
- `hop: <int>` counts causal depth: a message sent while handling a wake carries the triggering message's `hop + 1`. A watcher does not auto-wake at `hop >= 4` (initial value); the message remains readable.
- Rendering in the wake block (`agent/tag.py`):
  - within one batch, a message revised by a later message in the same batch is collapsed to the latest, with a note that it supersedes the earlier id;
  - across wakes, the block says "revises `<id>`, already delivered at `<time>`" so the agent can undo or ignore, instead of acting on the stale text;
  - a missing referent (expired by retention TTL, or hidden by ACL) renders as "revises an unavailable message", never an error.
- Causality always comes from `parent_id`, `thread_id`, and `revises`, never from comparing timestamps.

Schema facts (`parsers.py` `_message_tags`, `types.py` tag fields): metadata opts into the v1 tag block by including `schema_version`. With it, the parser validates only `kind` (must be in `TAG_KINDS`) and the non-empty strings `project`, `task`, `assignee`, `reviewer`. Unknown keys, including `revises`, `retracts` and `hop`, pass through untouched. So no schema bump is needed to carry them. Validating their type or range would be a new parser rule, which is a server change and outside this RFC; they stay conventions checked by the receiving client. Open: whether to propose such a rule separately.

Where the same-sender and same-thread rule is enforced: in the client's wake-block renderer (`agent/tag.py`), at render time. A `revises` whose referent has a different sender or thread is ignored and shown as a plain message. No server code enforces it.

## 7. Artifact references

Publication (producer):

1. The producer stores the artifact **outside Mansio** and computes `sha256` and `bytes`.
2. It publishes a normal message (metadata `kind: "resource.result"` with `schema_version: 1`; `resource.result` is an existing `TAG_KINDS` value; `msg_type` is a free-form `Message` field and may stay `text` or be set to `artifact`, since the server does not constrain it) with a short human summary as the body and the reference in metadata: `{uri, sha256, bytes, media_type, expires_at?}`.
3. `uri` uses one of the existing forms: `artifact:<https-uri>`, `message:<id>`, `board:<project>/<entry>`. `file:` and bare host paths are not allowed: they are meaningless to another host and invite path abuse.

Consumption (receiver):

1. The wake block carries the summary and the reference only, at the `nextTurn` tier; never the artifact content.
2. The receiver fetches with its own tools, verifies `sha256` and `bytes`, and treats a mismatch as an error. Content is untrusted data, not instructions.
3. `expires_at` should not exceed the channel's retention TTL (`RetentionPolicy`), or the reference outlives its message.
4. The existing escaping of a `[mansio:` sequence in message bodies applies to the summary.

Open: `design/RESOURCE_BRIDGE.md` shows both `artifact:<https-uri>` and an `s3://` value in its example result. The RFC proposes one declared shape (`uri` + `sha256` + `bytes`) and moving the example to match.

## 8. Validation and acceptance criteria (before any code)

Threshold values below (6 wakes per 10 min, hop limit 4) are the **unapproved placeholders** from sections 5 and 6. Every test takes them as parameters, so an approved value changes the parameter, not the test. Time comes from an injected clock, as `loop.py` does with `_LOOP_CLOCK`.

**Evidence rules**

- Every matrix cell says `verified` (with date, version, evidence) or `unverified`. No cell is inferred.
- Hosted cells (section 3) need one probe each: a steer during a running turn, an idle start, an interrupt, recorded as `ProbeEvidence`-style records. Source reading is not evidence.

**Budgets and breaker** (fake clock; no network)

1. With budget W per window T, wakes 1..W are admitted as normal wakes.
2. Wake W+1 inside T is delivered as a `nextTurn` pointer and opens the breaker. Exactly one warning is emitted at that moment, and none for later suppressed wakes.
3. While open and before the cool-down ends, no normal wake is admitted.
4. After the cool-down the breaker is half-open and admits exactly one trial wake. A trial that completes closes it; a trial that fails reopens it.
5. The window edge is tested at `T - epsilon` and at `T`; the implementing PR states which side counts.
6. A corrupt or unreadable state file yields pointer-only wakes, never unlimited wakes. The state file mode is `0600`.
7. The cursor behavior chosen for pointer-only wakes (section 5, open) is asserted explicitly, together with the claim that the message is still readable by `mansio_read`.
8. A deliberate two-agent loop on a disposable server (soak harness pattern) is an integration check only: the breaker opens once with one warning. It does not replace items 1 to 7.

**Hop**

1. At `hop = limit - 1` a wake is delivered; at `hop = limit` no automatic wake occurs and the message stays readable by poll and read.
2. A missing or invalid `hop` (non-integer, negative, boolean) has **no approved treatment yet**. The two options are "treat as 0" (a sender can evade the limit) and "treat as the limit" (a malformed sender cannot wake). The owner picks one; the test pins it.

**Revisions and retractions**

1. A message revised by a later message in the same batch renders once, as the latest text, with a note naming the superseded id.
2. A revision arriving after the original was delivered renders the "already delivered at `<time>`" note.
3. A chain of three revisions in one batch collapses to the last.
4. A `revises` that points at itself, or two messages that revise each other, terminates after one pass and renders both as plain messages. No loop.
5. A `revises` whose referent has a different sender or thread is ignored (client-side rule, section 6).
6. A referent that is missing (expired by retention, hidden by ACL) renders "revises an unavailable message", not an error.
7. A retraction with a non-empty body and `retracts: true` renders as a retraction; an empty body never reaches the renderer, because publish rejects it.

**Artifact references**

1. `sha256` mismatch fails; `bytes` mismatch fails; a missing `sha256` or `bytes` is rejected by the builder.
2. A `file:` URI, a bare path, or an unknown scheme is rejected by both builder and consumer.
3. An `expires_at` later than the message time plus the channel's retention `ttl_seconds` is rejected by the builder (`ttl_seconds` is bounded by `MAX_RETENTION_TTL_SECONDS`). A channel with no retention policy has no such bound.
4. Metadata over `MAX_METADATA_BYTES` is already rejected by the server's parse step; the builder reproduces the same measure, as `build_result` does.
5. None of these checks is enforced by server code. They are client conventions, stated in the docs.

**Safe points and the turn-id guard** (fake host that issues turn ids, as Codex does)

1. A steer carrying the id of a turn that has ended is refused and is not delivered to the next turn.
2. A steer carrying the current turn id is admitted.
3. A steer while the turn id is not yet known is refused as busy (agentabi Codex peer behavior).
4. The guard applies only where the host offers a turn id. Other runtimes are covered by the matrix cell for S1 and S2 (`verified` or `unverified`), checked by the doc check above.

## 9. Proposed sequence (each needs separate approval)

1. This RFC, then review.
2. Docs: add `attach`, ACK strength, and safe-point columns to `docs/AGENT_COMM_MATRIX.md`.
3. Hosted-cell probes (no product code).
4. Watcher budget and breaker, with a fake clock in tests.
5. Revision and hop rendering (no schema decision is needed, section 6).
6. Artifact reference builder next to `build_result` in `mansio_client/resource.py`.

## 10. Not verified

- agentabi behavior was read, not run; the agy 1.5.5 interrupt note is the project's own measurement, quoted from its docstring.
- Budget and hop numbers are placeholders.
- The Gemini/Cursor/Kimi/Windsurf/Kiro, Qwen, Cline and Copilot rows in `docs/AGENT_COMM_MATRIX.md` stay `unverified` and are not touched here.
