# Runtime worker and Agent↔Agent vertical slice (v1)

Status: **minimal vertical slice for MIGRATION.md gates 1, 2, and 5**. No
server, no production deployment, no NFS SQLite WAL, and no new third-party
dependency.

## Baseline proof and missing interfaces

On v1 `main` at `e8c6b84` (mailbox from #594, artifact contract from #595) a
manual two-agent flow was run with real Rosetta `inkling-2-small` through the
documented TLS tunnel (`127.0.0.1:18443`, SNI
`rosetta.service.oaklight.top`):

| Check | Result |
| --- | --- |
| user → alice (solve 6*7) → bob (verify artifact) → ack | passed in 1.6 s |
| alice answer / bob verdict | `42` / `PASS` |
| artifact handoff | published and resolved by digest through `LocalCas` |
| worker/adapter contract | missing |
| crash-safe side-effect idempotency | missing; a crash between runtime call and ACK repeats work |
| safe-point/budget/revision handling | missing; only raw mailbox fencing exists |
| typed message envelope / hop / revision validation | missing |

The baseline script is a proof only; it has no worker layer, so every
reset/retry/validation step had to be written by hand.

## Implemented slice

New stdlib modules:

- `src/mansio_v1/envelope.py` — versioned typed body: `text`, optional
  `ArtifactRef`, `hop`, `revises`, `retracts`; rejects unknown fields,
  malformed artifacts, control characters, oversized text, and invalid hops.
- `src/mansio_v1/runtime.py` — narrow `RuntimeAdapter` protocol
  (`capabilities`, `safe_point`, `invoke`), agentabi-shaped
  `RuntimeCapabilities`, `SafePoint`/`SafePointPolicy`, and deterministic
  `WakeBudget`/`CircuitBreaker`.
- `src/mansio_v1/worker.py` — `AgentWorker` over `Mailbox` + `LocalCas` with a
  namespaced `runtime_meta`/`runtime_effects` journal.
- `src/mansio_v1/rosetta.py` — OpenAI-compatible chat adapter using the
  documented tunnel `connect_to` pattern and stdlib HTTPS only. Its default
  capabilities mark idle/safe_point `experimental`; `probe()` must perform a
  successful live request before they are upgraded to `verified`.
- `src/mansio_v1/agentabi_adapter.py` — optional, lazy-import adapter. No
  module-level `agentabi` import and no declared dependency; default
  capabilities stay `theoretical`, so the worker defers until a live probe
  justifies `verified`.

### Worker contract

1. `poll_once()` flushes pending replies, recovers expired claims for the
   recipient, checks for a pending row, and asks the safe-point policy and
   circuit breaker before claiming. No row means no claim and no budget use.
2. `Mailbox.claim` leases one row with owner/fence/revision. `wake_hint()` is
   only a hint: delivery always comes from the durable row.
3. The envelope is validated, hop limit is enforced, and an attached
   `ArtifactRef` is resolved and integrity-checked through `LocalCas` as the
   recipient before the adapter runs.
4. Effect key = `message_id + body SHA-256`. If the journal already holds a
   result for that key, the adapter is not called again.
5. After `adapter.invoke`, the worker renews the claim. Renewal fails with
   `StaleFence`/`RevisionConflict` if the lease expired, another worker took
   over, or the message was superseded; the result is discarded and no reply
   is sent.
6. Artifact payloads are published idempotently with `producer`,
   `task=message_id`, `base_revision=claim.revision`, and readers limited to
   reply recipient/sender (excluding the producer).
7. Adapter output is validated before side effects: text length/bounds,
   types, reply envelope, and artifact/cas pairing. Invalid output is ACKed
   with an `invalid_output` error result instead of escaping `poll_once` or
   being retried on every lease.
8. The result and deterministic reply body/id are committed to
   `runtime_effects` through the L1 public seam
   `Mailbox.fenced_transaction(claim)`: one `BEGIN IMMEDIATE` transaction
   validates the live claim (matching owner/fence/revision and
   `now < lease_until_ms`) before and after the callback and commits the
   journal write, without L3 naming or querying `mailbox_*` tables directly.
   A lease expiry during artifact publication therefore cannot persist a
   reusable effect row. A crash before ACK with a validly committed effect
   replays the stored result without a second model call; the journal is
   checked before resolving an input artifact, so an artifact unpublished
   after commit does not break replay.
9. `Mailbox.ack` is fenced. After ACK, the deterministic reply is enqueued
   (`sender=worker`, `revises=trigger id`, `hop=trigger hop + 1`). A crash
   between ACK and reply is repaired by `flush_pending_effects()`. When
   multiple agents share one runtime journal database, pending-effect
   reconciliation is scoped to mailbox messages addressed to the calling
   `agent_id` so another worker cannot enqueue a reply with the wrong sender.
   Replies are idempotent because the message id and body are deterministic.
10. Supersession gives the new body a different digest and therefore a
    different effect key; stale journal rows are marked `stale` and never sent.
11. Every admitted circuit-breaker trial reports exactly once: uncaught
    exceptions call `report(False)` before propagating, so a half-open trial
    cannot stay in flight forever. Non-exception failure statuses report a
    failed trial.
12. **Graceful exit.** `request_stop()` (signal-safe: it only sets a flag) or
    `serve(install_signal_handlers=True)` on SIGTERM/SIGINT makes `poll_once`
    return `stopping` without claiming. A claim already taken but not yet
    handed to the adapter is returned with the existing fenced
    `Mailbox.release` (exact owner, fence, revision, live lease), so another
    worker can claim it without waiting for lease expiry. Outcomes:
    `released`, or `release_stale` when the release lost a race (a committed
    ACK, an expiry reclaim, or an earlier release); `release_stale` changes
    nothing. The release is attempted only where no adapter work exists for
    the claim: after the adapter was invoked the turn is finished normally
    (journal, ACK, reply), and a failing adapter call keeps its lease, because
    the external effect is ambiguous. A claim whose effect is already
    journaled is ACKed from the journal, never released (a `stale` row from an
    older body does not count and is left untouched). Stop is permanent for a
    worker instance; a second signal during `serve` restores the previous
    handlers and re-raises it, so a hung adapter can still be interrupted. SIGKILL, a crash or
    a partition cannot release; they rely on lease expiry. A released claim
    keeps its attempt count, as with expiry, and the next claim adds one.
    Releases never dead-letter a message by themselves (it stays claimable and
    ACKable past `max_attempts`), but each release spends one claim of the
    crash-retry budget: `attempt` counts claims, so after `max_attempts - 1`
    releases the next claim is the final attempt, and if its lease expires the
    message moves to `dead` instead of being requeued. This narrows
    duplicate-work windows; it does not make execution exactly-once.

Schema ownership stays namespaced: `runtime_meta` stores schema version 1 and
`runtime_effects` holds results. The module never reads or writes
`PRAGMA user_version`, so mailbox, artifact catalog, and runtime journal share
one SQLite file on a local non-NFS filesystem (ext4 is the intended active
storage; the live smoke below used `/tmp` tmpfs, checked post-hoc).

### Safe points, budget, revision (selective RFC #584)

- **Safe points**: `IDLE` (S0), `TURN_BOUNDARY` (S1), `MID_TURN` (S2). A point
  is usable only when its capability status is `verified`; `experimental`,
  `theoretical`, and `unsupported` do not enable delivery, and there is no S3
  entry. Unverified points defer without claiming.
- **Budget/breaker**: sliding window of admitted wakes; exhaustion opens a
  breaker with exactly one warning and leaves the message pending and readable;
  after cooldown a single half-open trial closes on success or reopens on
  failure; operator `reset()` is explicit.
- **Revision**: mailbox fencing plus worker renew-before-commit; `revises`
  requires an existing same-sender target and rejects cycles; retractions need
  non-empty text; replies carry `revises` and incremented `hop`.
- **Hop**: messages at `max_hop` are acknowledged as `hop_limit` without
  invoking the runtime and remain readable in the mailbox.
- **Lease/timeout contract**: adapters that know their maximum call duration
  expose `invoke_timeout_ms` (Rosetta: `ceil(timeout * 1000)`). The worker
  rejects `lease_ms < invoke_timeout_ms + 5000 ms` with `ValueError`.
  `AgentWorker` defaults to 120 000 ms and the Rosetta adapter defaults to a
  90 000 ms timeout, so the defaults are compatible; a deployment that raises
  the timeout must also raise the lease or add a heartbeat. An adapter that
  violates its own declared timeout still loses the lease and is fenced by
  `renew`/`save_result`, so its stale result is never committed or replied.

## Comparison of existing source interfaces

| Source | Actual interface observed | Decision / reuse |
| --- | --- | --- |
| agentabi `0.5.0` / `ccf68c0` | `Provider` and `PeerAdapter` protocols (`send`/`steer`/`wait`/`inbox`); additive `RuntimeCapabilities` statuses `verified`/`theoretical`/`unsupported` on research branch, absent from 0.5.0 | Adopt the Protocol + typed capability shape; lazy optional `AgentAbiSessionAdapter`; no dependency; unprobed defaults stay non-verified |
| toolregistry | `ExecutionBackend`/`ToolProjection` protocols with no imports from internals; shared async loop in `AsyncRuntime` | Reuse the narrow-protocol, no-internal-import seam; keep worker synchronous (no shared loop needed for one blocking turn) |
| llm-rosetta | Converter/gateway IR plus stdlib HTTP client helpers; no client class for outbound chat | No translation needed for one OpenAI-compatible endpoint; reuse stdlib transport seam and tunnel pattern, not the gateway |
| Mansio v0 (`mansio-client`) | `WakeDriver` (`enqueued`/`processed`/`failed`), `MANIFESTS` tier support with `nextTurn` degradation, advisory `loop.py` | Reuse semantics: notification hint is not delivery proof; safe-point degradation; turn budget/breaker replaces advisory-only counting; no v0 imports |
| cicada | General agent framework built on `openai` SDK classes; no narrow runtime capability protocol | Not adopted; too broad for this seam |
| toolregistry-hub / polyseek | Tool-provider modules and API clients | Not applicable to agent turn execution |
| fairness / multimodel probes | Proven TLS SNI `connect_to` socket pattern to `127.0.0.1:18443` | Reused directly in `rosetta.py`; public DNS is never resolved by default |

### Dependency decision

No third-party dependency is added. The slice needs only stdlib (`sqlite3`,
`http.client`, `ssl`, `socket`, `json`, `hashlib`). A modest dependency is
justified when adding provider translation or async fan-out; the seams are
`RuntimeAdapter` and the journal/worker split, so a later adapter can wrap
`llm-rosetta` or a client library without changing coordination code.

## Tests and evidence

Deterministic suite:

```bash
python3 -m pytest tests -q
```

New coverage (`tests/test_runtime_contract.py`, `tests/test_worker.py`):

- envelope validation roundtrip and rejection rules;
- agentabi capability mapping, verified-only safe-point policy, mid-turn refusal;
- breaker window edge `T-ε`/`T`, one warning, half-open single trial, close/reopen;
- two-agent artifact handoff with `LocalCas` access checks;
- crash after effect commit replays without re-invoking the runtime;
- crash after ACK flushes deterministic reply exactly once;
- supersede during invoke and after effect commit fences stale results;
- lease takeover rejects stale ACK; wake hint without row does nothing;
- budget exhaustion keeps the message pending and readable; hop suppression;
- revision/retraction/cycle validation; shared DB schema versioning;
- optional agentabi adapter and Rosetta adapter configuration/prompt tests;
- oversized adapter output ACKed as `invalid_output`; Rosetta response cap
  (`1 MiB`) and `spawn=unsupported` metadata;
- lease validation against `invoke_timeout_ms` (including the default
  120 s / 90 s pair), long inference inside the declared timeout, long
  inference past the lease fenced stale, and Rosetta `probe()` gating of
  `verified` idle/safe_point capabilities;
- sanitized Rosetta response metadata (`model`, `finish_reason`, token usage
  counts) without key or content logging; the live smoke script asserts the
  returned model id matches the requested model and `total_tokens > 0`.

Live opt-in E2E (`tests/test_e2e_rosetta.py`,
`scripts/e2e_two_agent.py`):

```bash
# tunnel to 127.0.0.1:18443 must exist; ROSETTA_API_KEY in env
MANSIO_RUN_LIVE_ROSETTA=1 python3 -m pytest tests/test_e2e_rosetta.py -q
python3 scripts/e2e_two_agent.py
```

Observed 2026-12-19 with `inkling-2-small` over `127.0.0.1:18443` (SNI
`rosetta.service.oaklight.top`): three turns (`alice` → `bob` → `alice`), four
mailbox rows (three acked, final pending for `user`), final hop 3, final
artifact `sha256:f0bdd81e...` resolving as `user` with `pass: true`, elapsed
about 2.5 s. (Re-run values vary by model output.) The script now runs one
initial `probe()` request before those turns; the observation above predates
that probe addition. A hand-curated, sanitized summary manifest and summary
log from a smoke at exact HEAD `b4d5bc0` are archived under
`results/runtime-e2e/2026-12-19-smoke-b4d5bc0.manifest.json` and `.log`; they
are not raw stdout/stderr transcripts and have no committed generator. The
manifest records its own provenance limits: the earlier unsupported ext4
claim is corrected by a post-hoc tmpfs check, per-turn HTTP status was not
directly recorded, site policy is not verified in the archive, and the key
scan is not reproducible from committed files. Live model outputs and token
counts are not independently reproducible without tunnel/key access;
deterministic IDs, digests and metadata structure are reproducible offline.

## Limits and rollback

- Runtime invocation is at-least-once if a crash occurs before the journal
  commit; the journal makes commit/ack/reply idempotent after that point.
- No background lease heartbeat: the explicit contract requires
  `lease_ms >= invoke_timeout_ms + 5000 ms`; an adapter that overruns its own
  timeout is fenced but may be retried, so keep `invoke_timeout_ms` truthful.
- Budget/breaker state is per worker instance in memory; persistence and
  single-flight wake scheduling remain later work.
- Delivery uses polling (`poll_once`); `wake_hint` is not a transport.
- Local SQLite file only; no cross-host lease, authentication, or server.
- Rollback: revert the new modules, tests, script, and docs; no existing
  mailbox/artifact schema or file is modified.
