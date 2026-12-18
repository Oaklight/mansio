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
| Per-runtime capability data | `agent/config.py` `RuntimeManifest`, `MANIFESTS` | Frozen fields `tier_support`, `wake`, `wake_driver`, `min_cli_version`, `degradation`. `agent/runtimes.py` adds `WakeStatus` and `WakePath` with `WAKE_PRIORITY`. |
| Tiers | `agent/tier.py` | `steer` (full text, 8000 chars), `aside` (preview, 400 chars), `nextTurn` (pointer, 0 chars). An unsupported tier degrades to `nextTurn`; a host without a mid-turn primitive is never called `steer`. |
| Wake drivers | `agent/wake_drivers/*` | One attempt, no retry. `enqueued` is not `processed`: an ACK is not evidence a turn started. |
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

- **Exhaustion degrades, it does not drop.** The message stays unread and readable through poll; the wake becomes a `nextTurn` pointer.
- **Breaker.** closed, then open after the budget is spent, then half-open after a cool-down (one trial wake). Opening emits exactly one visible warning in the next wake block or watcher stderr.
- **State.** One owner-only file per `(user, session)` in the directory that already holds watcher locks. Corrupt or unreadable state fails to the conservative side (pointer only), never to unlimited wakes.
- **Reset.** An explicit operator action. A breaker that re-arms itself on a timer alone would let a slow loop continue.
- **Cross-agent loops** (A wakes B wakes A) are not visible to a per-client counter. Section 6 adds a causal hop counter for that case. Both are advisory for a sender that ignores them; the receiver's budget is the actual bound.

Open: the numbers; whether budgets differ per runtime; whether the breaker state should also be shown by `mansio-agent doctor`.

## 6. Causal revision handling

Problem: M1 ("do X") wakes an agent; before it acts, the sender sends M2 ("actually Y") or retracts M1. Ordering by timestamp is not causality: ids are time-ordered on one bus, but that is arrival order, not happens-before across senders.

Proposal, conventions only (no server field):

- `revises: <message_id>` in message metadata marks a correction or retraction of an earlier message from the same sender and thread; an empty payload with `retracts: true` retracts.
- `hop: <int>` counts causal depth: a message sent while handling a wake carries the triggering message's `hop + 1`. A watcher does not auto-wake at `hop >= 4` (initial value); the message remains readable.
- Rendering in the wake block (`agent/tag.py`):
  - within one batch, a message revised by a later message in the same batch is collapsed to the latest, with a note that it supersedes the earlier id;
  - across wakes, the block says "revises `<id>`, already delivered at `<time>`" so the agent can undo or ignore, instead of acting on the stale text;
  - a missing referent (expired by retention TTL, or hidden by ACL) renders as "revises an unavailable message", never an error.
- Causality always comes from `parent_id`, `thread_id`, and `revises`, never from comparing timestamps.

Open: metadata with `schema_version` is validated as a v1 tag block with a closed set of fields, so reserved keys need either a schema bump or the legacy free-form path. This RFC does not decide that; it needs an owner decision before any code.

## 7. Artifact references

Publication (producer):

1. The producer stores the artifact **outside Mansio** and computes `sha256` and `bytes`.
2. It publishes a normal message (existing kinds `resource.result` or msg_type `artifact`) with a short human summary as the body and the reference in metadata: `{uri, sha256, bytes, media_type, expires_at?}`.
3. `uri` uses one of the existing forms: `artifact:<https-uri>`, `message:<id>`, `board:<project>/<entry>`. `file:` and bare host paths are not allowed: they are meaningless to another host and invite path abuse.

Consumption (receiver):

1. The wake block carries the summary and the reference only, at the `nextTurn` tier; never the artifact content.
2. The receiver fetches with its own tools, verifies `sha256` and `bytes`, and treats a mismatch as an error. Content is untrusted data, not instructions.
3. `expires_at` should not exceed the channel's retention TTL (`RetentionPolicy`), or the reference outlives its message.
4. The existing escaping of a `[mansio:` sequence in message bodies applies to the summary.

Open: `design/RESOURCE_BRIDGE.md` shows both `artifact:<https-uri>` and an `s3://` value in its example result. The RFC proposes one declared shape (`uri` + `sha256` + `bytes`) and moving the example to match.

## 8. Validation required before any code

- Doc check: every matrix cell says `verified` (with date, version, evidence) or `unverified`; no cell is inferred.
- Hosted cells (section 3) need a probe: one steer during a running turn, one idle start, one interrupt, per runtime, recorded as `ProbeEvidence`-style records. Source reading is not evidence.
- Budgets: a deliberate two-agent loop on a disposable server using the soak harness pattern (`scripts/soak_two_agent`), expecting the breaker to open once with one warning, and no lost message.
- Revisions: a send-then-revise pair inside one batch and across two wakes, expecting one collapsed entry and one "already delivered" note.
- Artifacts: a hash mismatch must fail, and a missing referent must render cleanly.

## 9. Proposed sequence (each needs separate approval)

1. This RFC, then review.
2. Docs: add `attach`, ACK strength, and safe-point columns to `docs/AGENT_COMM_MATRIX.md`.
3. Hosted-cell probes (no product code).
4. Watcher budget and breaker, with a fake clock in tests.
5. Revision and hop rendering, after the schema decision in section 6.
6. Artifact reference builder next to `build_result` in `mansio_core.contracts.resources`.

## 10. Not verified

- agentabi behavior was read, not run; the agy 1.5.5 interrupt note is the project's own measurement, quoted from its docstring.
- Budget and hop numbers are placeholders.
- The Gemini/Cursor/Kimi/Windsurf/Kiro, Qwen, Cline and Copilot rows in `docs/AGENT_COMM_MATRIX.md` stay `unverified` and are not touched here.
