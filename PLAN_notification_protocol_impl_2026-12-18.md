# Implementation and test plan (NOT part of PR #584; kept on its own branch, never on the RFC branch)

> **STATUS: IMPLEMENTATION BLOCKED.** No code may start until the owner decides: (1) cursor semantics on wake, (2) missing/invalid `hop` treatment and whether the server validates, (3) the new `based_on` field, (4) the fork-conflict rule. Every option below is an **alternative**; this plan selects none. Where text says "the chosen option", it means whichever the owner picks. The only item that does not depend on these four is the artifact validator, and it still needs the size cap and the `RESOURCE_BRIDGE.md` shape.

Basis: RFC `design/RFC_RUNTIME_NOTIFICATION_CAPABILITIES.md` at `20227d9`, Mansio `master` `c420374`. Plan only: nothing is implemented. Facts below were read from source; behavior is not run.
Every item depends on an owner decision marked **[D]**. Where a decision is open, the plan states both options and picks none.

## 0. Is anyone already doing this?

No evidence of overlap (checked 2026-12-18): no open PR, remote branch, or open issue about wake cursor, hop, revision or artifact validation (open PRs are only #581, #583, #584); no `revises`, `retracts` or `hop` string in `packages/*/src` on master or in the two other feature worktrees (`hook-scopes`, `progress-monitor`, which cover hook scopes and a LocalMCP monitor); no live agent session found whose title matches. Limits: I read only the last lines of two other panes, so a session working privately on this would not show up. Epics #516 (client SDK / agent wake) and #519 (resource bridges) are the natural parents.

## 1. Cursor not advanced on wake  (client only, [D] cursor semantics)

Facts: `watch.py` `wait_for_messages` uses `AgentDelivery.pull`, which advances the subscription before it returns (at-most-once). `read` and `check_unread` never advance. `check_unread` returns **counts per channel, not ids**. No server peek or commit primitive exists.

Design:
- Detect with `check_unread_report` (it returns `unread` counts plus a `capped` channel list; plain `check_unread` returns counts only and hides the cap), then fetch ids with a cursor-free `read`. A count is a lower bound when its channel is in `capped` (`UNREAD_MAX_PAGES`). The watcher keeps a local, persisted **woken-id set** per `(user, session)` (same private directory as the watcher lock), bounded by count and age. It wakes only for ids not in the set.
- The wake text is a pointer (`nextTurn` tier). The agent consumes the message with `mansio_poll`, which advances the cursor as today. So the wake is a doorbell; the consumer's poll is the acknowledgement.
- The first-arm backlog skip stays as is (deliberate at-most-once, `skip_backlog`).
- The header "N new message(s) were consumed" (`watch.py`, `tag.py`) becomes wrong and must change.

Acceptance tests (fake delivery, fake clock):
1. After a wake, `pull` still returns the message (cursor unchanged).
2. An in-turn `mansio_poll` consumes it; the watcher then sees no unread and does not wake again.
3. The same id is never woken twice while it is in the woken set, including across a watcher restart.
4. Eviction: past the cap or age the id may wake again, exactly once, and the budget (RFC section 5) still bounds it.
5. Backlog skip behavior is unchanged.
6. Wake text no longer claims messages were consumed.
7. Two watchers on one session: the lock still gives one winner (exit 3 for the other).

Adversarial tests (all with fake delivery and fake clock; expected outcome is stated as a property, not a chosen default):
8. **Capped unread reporting.** A channel is in `capped` and its count is a lower bound (for example, more than `UNREAD_MAX_PAGES` pages of unread). Property: the watcher never treats a capped count as exact, never concludes "no unread" from a capped zero-progress scan, and still finds a new id that lies beyond the scanned pages once earlier ids are polled. A capped channel must not hide an unread id from the wake decision, and must not wake forever on the same first page. (Options for the owner: scan deeper, wake on `capped` itself, or wake once per capped episode.)
9. **Hop-suppressed unread loop.** Messages at `hop >= L` are suppressed from auto-wake but stay unread, so `check_unread_report` keeps reporting them. Property: the watcher does not re-evaluate and re-wake in a tight loop (no busy loop, no repeated wake, no repeated log or budget spend per poll cycle), and a later message below the limit still wakes. Suppressed ids need an explicit state (for example, recorded as seen-suppressed) separate from the woken set; whether suppressed ids enter the woken set is open.
10. **Corrupt woken-set.** The persisted file is truncated, invalid JSON, wrong type (list of ints, object with a string `ids`), has a huge size, has unknown version, is unreadable (permission), or is a symlink or not owner-only. Property: the watcher starts, never raises out of the wake loop, never follows a symlink outside its directory, and recovers to a defined state. Which recovery is chosen (empty set that may re-wake each backlog id once, or fail closed with no wakes until repaired) is an owner **[D]**; either way the budget (RFC section 5) must still bound re-wakes, and a write is atomic (temp file plus rename) so a crash cannot produce a half file. A concurrent second writer is excluded by the session lock.
11. **Artifact injection into the wake block.** Current facts (read from `agent/tag.py`): the tag renders only `id`, `channel`, `sender`, `session` (each through `_tag_value`, 128-char cap, `[mansio:` escaped); `steer` and `aside` also print the body through `_safe_text`, which keeps `\n` and `\t`; `metadata`, `thread_id` and artifact fields are **not rendered today**. So this test covers the existing renderer first, and artifact fields only if a later change starts rendering them. Input: a message whose body, `sender` or `channel` contain `[mansio:v1 ...]`, newlines, ANSI or other C0 controls, bidi overrides (category Cf, escaped because not printable), very long text, or a line that imitates the wake header (`[mansio] Wakeup: N new message(s) ...`) or the `--- #channel id=... ---` separator. Properties that hold today and must stay: no raw `[mansio:` survives; control characters are escaped; each field and body is capped; the `nextTurn` pointer tier prints ids and sender only, never the body. **Open, not true today:** because the body keeps newlines, a body line can imitate the header or a separator, so "a forged header line cannot appear outside the header" is NOT guaranteed. Options for the owner: (a) accept it and document that the header is advisory; (b) prefix or indent every body line; (c) escape a leading `[mansio]` per line. The test asserts whichever option is chosen. If artifact fields (`uri`, `media_type`, `sha256`) are ever rendered, they must use the same `_safe_text` escaping and cap, and a pointer-only wake must not fetch or follow an artifact URI.

12. **Bounded per-cycle request cost (reviewer finding on `94c7aa1`).** Source fact: `check_unread_report` scans each matching subscription from its own cursor, up to `UNREAD_MAX_PAGES` (10) pages per channel (`subscriptions.py` scan loop, about line 492), plus a `channel_list` call. A non-consuming wake leaves messages unread, so this scan repeats on every watcher cycle until the agent polls. The benchmark (`e475787`) found empty-poll load to be the first scaling limit, and a cycle with unread backlog costs more than the empty query it counts. Property, with a fake delivery that counts calls: for a fixed backlog of U unread messages across C channels and a fixed number of cycles K, the total request count is bounded by a stated formula in the implementing PR (for example `K * (1 + C * pages_scanned)`), is measured in the test, and does not grow with K beyond that formula when nothing new arrives. Cases: empty backlog (1 cheap detection per cycle), backlog below the page cap, backlog at and above `UNREAD_MAX_PAGES` (capped), and a hop-suppressed backlog (test 9). The test fails if the watcher rescans an unchanged backlog on every cycle without a bound. How to bound it is an owner **[D]**; alternatives: (a) remember the last scanned position per channel, (b) back off the cycle interval while unread is unchanged, (c) detect with a cheaper signal first and scan only on change, (d) accept the cost and document it. This plan chooses none. Any number here is a measurement target, not a default.

Compatibility risks:
- At-most-once becomes at-least-once **notification**: an agent that polls in-turn and also gets a pointer can see one message twice (already listed in `COORDINATOR_WAKEUP.md` failure modes).
- A message the agent never polls stays unread and keeps counting; only the woken-set and budget stop a re-wake.
- Pattern subscriptions (#582) keep a per-stream cursor map; the watcher polls the default unfiltered subscription, so a pattern selector needs a separate decision.
- Hosts differ in what a wake delivers (Claude exit 2 stderr, Codex fixed queue prompt); only the text source changes.
- Old and new watchers never overlap on a session (file lock), so version skew is harmless.

## 2. Invalid-hop rejection  ([D] treatment of missing/invalid, [D] whether the server validates)

Facts: `_message_tags` passes unknown keys through; publish accepts an optional `metadata` object (MCP `metadata` param exists), so `hop` is set by whoever builds the call. Nothing sets it automatically.

Options (owner picks): (a) receiver-side only: invalid `hop` is treated as the limit (fail closed) or as 0 (evadable); (b) additionally the client **builder** raises on invalid; (c) a server parser rule rejects invalid `hop` when `schema_version` is present (a wire-contract change, outside the RFC).

Acceptance tests (parameterized by the limit L):
1. `hop = L-1` wakes; `hop = L` does not auto-wake and stays readable by poll and read.
2. Invalid values: `"3"`, `3.0`, `True`, `False`, `-1`, `None`, `[]`, `{}`, `2**63`, missing. Each is treated per the chosen option. `True` is rejected explicitly because Python's `bool` is an `int`.
3. Builder: a new send made while handling a wake carries parent `hop + 1`.
4. If (c): a message without `schema_version` is unaffected (legacy path).
5. Hop-suppressed unread must not loop the watcher: see section 1, test 9. This test is part of both items.

Compatibility risks:
- (c) breaks mixed-version rollouts: a server that rejects first makes older clients that send a string `hop` fail with 400. Client first, server last, if ever.
- **Main unresolved semantic:** nothing propagates "I am handling a wake at hop N" into the next send. The model must copy the hop from the wake block into `metadata`. So `hop` is advisory; the receiver budget is the real bound. Automatic propagation needs a host-specific mechanism that I have not found.

## 3. Revision fencing  ([D] new `based_on` field, [D] fork rule)

"Fencing" is not in the approved RFC. This plan reads it as: a result that was produced from a superseded revision is marked stale. That needs one new convention beyond `revises`/`retracts`/`hop`: `based_on: <message_id>` on a result, naming the revision it acted on. It needs an RFC amendment before code.

Design: client-side only, in `agent/tag.py` rendering plus a helper that resolves the latest revision of a root within one `thread_id` (the poll path already filters by `thread_id`; the server cannot filter on `revises`). Order by explicit chain, never timestamps.

Acceptance tests:
1. Result with `based_on` = latest revision: rendered normally.
2. `based_on` = superseded revision: rendered with a stale marker naming the latest id.
3. Fork: two messages revise the same target. Both render, with a fork warning; the winner rule is the owner's **[D]** (bus order is arrival order, not happens-before).
4. Self-reference and 2-cycle terminate in one pass; chain of 3 collapses to the last; cross-sender or cross-thread `revises` ignored; missing referent renders "unavailable".
5. A `based_on` that names an id the reader cannot see (ACL, retention, other thread) renders "unavailable", never an error and never a fetch outside the thread.
6. Retraction needs a non-empty body (publish rejects empty).
7. Bounded work: lookup is capped per render (page and count caps stated in the PR).

Compatibility risks: additive metadata, so legacy messages render as before; a thread longer than the cap resolves only inside it; retention TTL or ACL can hide a referent; cost grows with thread size unless capped.

## 4. Artifact reference validation  ([D] size cap, [D] `RESOURCE_BRIDGE.md` shape)

Design: a pure validator and a builder next to `build_result` in `mansio_client/resource.py`, plus `verify_bytes(data, ref)`. No network and no server code.

Checks: scheme allowlist (`artifact:` with https, `message:`, `board:`); reject `file:`, bare paths, `..`, and **userinfo or credentials inside a URL**; `sha256` is 64 lowercase hex; `bytes` is a non-bool integer within the cap; `media_type` shape; `expires_at` is timezone-aware and not later than message time plus channel `ttl_seconds` when a retention policy exists; serialized metadata within `MAX_METADATA_BYTES` (16384).

Acceptance tests (the first adversarial case below ties to section 1, test 11): each check above fails with a specific error; `verify_bytes` fails on a hash mismatch and on a length mismatch, checking length before hashing; a valid ref round-trips; a channel without retention has no expiry bound; unknown scheme rejected by builder and consumer. Adversarial: a `uri` or `media_type` carrying `[mansio:` or newlines is rejected by the validator or, if accepted as text, escaped in the wake block; a `uri` with a userinfo part, percent-encoded `..`, a mixed-case scheme, or a very long value is rejected; a bool, float or string `bytes` and an uppercase or short `sha256` are rejected; the validator never opens a network connection or file.

Compatibility risks: `result_ref` stays an opaque string for existing resource messages, so the new object is additive; `RESOURCE_BRIDGE.md` shows an `s3://` value that this allowlist would reject until the doc is fixed; a strict consumer may reject refs that an older producer emits.

## 5. Order and size

1. Owner decisions **[D]**: the five in the RFC, plus `based_on`, the fork rule, and the corrupt woken-set recovery. **Nothing below starts before this step is answered.**
2. Artifact validator (smallest, pure, no behavior change).
3. Hop rendering and builder (receiver-side only).
4. Revision rendering after the `based_on` amendment.
5. Cursor change last: it alters delivery semantics, needs the woken-set and budget from RFC section 5, and the wake text.
Each is its own PR with an independent review; none touches the server unless 2(c) is chosen.
