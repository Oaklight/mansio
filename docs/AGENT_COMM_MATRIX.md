# Agent communication matrix

Source: `docs_arch/index.html` section 11 and
`docs/AGENT_COMM_CONTRACT.md`. Evidence date: 2026-12-06. A status is
`verified` only after a named test and a measured date exist for that host.
Everything else is `未验证 / unverified`. The stable 14-tool contract in
`docs/AGENT_ENTRY.md` does not change.

`tool_surface` is manifest metadata: `mcp` is implemented; `cli`, `file` and
`native` are `未验证 / unverified`. Tier support is not the same as idle wake:
a tier can be documented by a vendor without a live wake probe.

## Per-CLI matrix

| CLI | Tier support | Idle-wake mechanism | Body role | ACK strength | Status |
| --- | --- | --- | --- | --- | --- |
| Claude Code | `aside` and `nextTurn`; `Stop.block` / `asyncRewake` exit 2 / `additionalContext`; label `wake-with-context`, not `steer` | Managed `Stop` + `asyncRewake` watcher. Channels / cross-session socket are preview only | stderr becomes a system reminder; channel `content` is the full body | No sender ACK; observe the transcript | Hook `verified` (2026-12-05/06, A5). Channels idle delivery: 未验证 / unverified |
| Codex CLI | Three tiers via app-server: `turn/steer`, `thread/inject_items`, `turn/start`; each has a precondition | `initialize` → `thread/resume` → `turn/start`; CLI `codex queue --thread` | user-role text | `turn/started` / `turn/completed`; hook output has no ACK | Dedicated-thread path `verified` (2026-12-05); `/hooks` trust gate 未验证 / unverified |
| OMP | Three tiers via `sendMessage(..., deliverAs=..., triggerTurn=...)` | `triggerTurn: true`; an external process needs an extension bridge | user role; `attribution` is available | Call confirms receipt only; echo confirms processing | Needs bridge; 未验证 / unverified |
| official pi | `steer`, `followUp`, `nextTurn`; no `aside` | `triggerTurn: true` through a live extension bridge; RPC mode closes idle | user role; `attribution` is available | Call confirms receipt only; echo confirms processing | 未验证 / unverified |
| Copilot CLI | Notification user message; close to three tiers from vendor docs | `notification` hook injects a leading user message; `/remote on` web submit | user role | fire-and-forget; no ACK | External trigger 未验证 / unverified |
| Antigravity / Amp | `injectSteps`; `appendUserMessage(steer:true)`; close to three tiers from vendor docs | `/schedule`; `agentapi send-message`; orb webhook + automations | prompt / handler input | Amp HTTP 200 means enqueued, not processed; check `thread.state` | Vendor capability; 未验证 / unverified |
| Qwen Code | `priority: "now" \| "next"`; partial tier coverage. `now` still queues: 未验证 / unverified | UDS user frame | `message.content` | API response; idle guarantee 未验证 / unverified | Candidate; 未验证 / unverified |
| Cline | `steer_message`; strict next-turn queue: 未验证 / unverified | hub `session.send_input` | `parts` | API response; idle guarantee 未验证 / unverified | Candidate; 未验证 / unverified |
| OpenCode | `additionalContext` + Stop continue; `aside` + `nextTurn` only | HTTP `session.prompt` | `prompt` | API response; idle guarantee 未验证 / unverified | Candidate; 未验证 / unverified |
| Gemini CLI / Cursor / Kimi / Windsurf / Kiro | `additionalContext` + Stop continue; `aside` + `nextTurn` only | No native external idle wake; file comments, in-loop hook, or a new turn | file text / UI queue | none | Degrade to nextTurn; 未验证 / unverified on each host |

Do not record "supported" for Qwen `now`, Cline strict queue, Copilot external
trigger, or Claude channels idle delivery. They are `未验证 / unverified`.

## Implemented idle-wake drivers (2026-12-06)

`mansio-agent wake --runtime <name> --message ... [--session-id ...] [--tier ...]`
routes through `wake.route`: the declared native path wins, otherwise the
request is written as a `nextTurn` pointer to `.mansio/outbox.jsonl`. Every
driver returns `enqueued` or `failed` only; neither means the model processed
the message. Unit tests use fakes and fake transports — no live host wake was
measured.

| Runtime | Driver | Native path | Fallback | Code tests |
| --- | --- | --- | --- | --- |
| Claude Code | `ClaudeDriver` | Writes a 0600 wake intent consumed by the installed Stop `asyncRewake` watcher; no external user-role injection exists | nextTurn outbox | `test_wake_claude.py`, `test_wake_intent_consumption.py` |
| Codex CLI | `CodexDriver` | `codex queue --thread <id> --message <text>` (confirmed by local `--help`) | nextTurn outbox | `test_wake_codex.py`, `test_agent_wake_cli.py` |
| OpenCode | `OpenCodeDriver` | `POST /session/{id}/prompt_async` on the local server; only 2xx counts as enqueue | nextTurn outbox | `test_wake_opencode.py` |
| agy | `AgyDriver` | ACP stdio `initialize` → `session/resume` → `session/prompt`; never auto-approves | nextTurn outbox | `test_wake_agy.py` |
| pi | `PiDriver` | Unix socket to the shipped extension → `pi.sendMessage(..., triggerTurn:true)`; RPC fallback attaches only to its own session | nextTurn outbox | `test_wake_pi.py` |

The tmux fallback is a registered driver (`TmuxDriver`): when a saved map is
configured and the declared native path is unavailable, `mansio-agent wake`
types the full body into an idle pane after its draft/busy check. It is
non-consuming and reports only `enqueued`; it is not a processed ACK. See
`test_wake_tmux.py`.

All five driver registrations and the CLI fallback are covered by
`test_wake_intent_consumption.py::test_registry_has_all_five_runtimes` and
`test_agent_wake_cli.py`. Live idle wake on each host remains
`未验证 / unverified`: run a real session and record its test name and date
before changing the status column above.

## Acceptance probe harness

`mansio-agent wake-probe --runtime <name> --session-id <id>` is a **dry run** by
default: it validates the profile, renders an echo-token probe message and writes a
`skipped` evidence row. Nothing is injected into a CLI and no model call is made.

Adding `--live` calls the registered wake driver once, then waits for the host's
acknowledgement (echo file or `turn/completed`). An enqueue result alone is
**not** a pass: the evidence row records `failed` with `ack_source="none"`. Evidence
is 0600 JSONL under `MANSIO_WAKE_PROBE_DIR` or
`XDG_STATE_HOME/mansio/wake-probe`, with `runtime`, `test_name`, UTC `date`,
`outcome`, `route`, `driver`, `ack_source` and `detail`. Use `--evidence-dir` to
override the location.

A live probe needs credentials, a live session and explicit user consent; none
has been run for this matrix. To promote a row from `未验证 / unverified`, run the
probe, keep its evidence file, and record the test name, date and outcome here.

A deployed-server smoke test found that `mansio_send` rejects flat channel
names with HTTP 400 while read/poll still accepts legacy plain names. Both
send paths now resolve a flat name to the unique visible `<namespace>/<stream>`
address, and `mansio-agent doctor` reports a non-failing namespace hint. The
default channel remains `agents` so existing poll and wake hooks are unchanged.

## Engineering acceptance checklist

Every item is unchecked and `未验证 / unverified` until its test name and
measured date are written here.

1. [ ] Per-CLI runtime manifest: `tool_surface`, `mcp`, `hooks_file`, `session_src`, `tier_support`, version gate and degradation path; installer skips MCP registration when the manifest says so. Acceptance: one test per runtime, idempotent reinstall, no overwrite of user hooks. 未验证 / unverified
1. [ ] CLI tool surface: stable tools map to `mansio-client` subcommands with one `--format json` envelope and fixed exit codes; skill lists commands, fields and errors. Acceptance: MCP and CLI return the same result for the same cases, and body text is escaped. 未验证 / unverified
1. [ ] File tool surface: workspace inbox/outbox JSONL plus a local bridge; concurrent writes take an exclusive lock. Acceptance: two identities exchange messages, a replay does not repeat work, and messages survive daemon exit. 未验证 / unverified
1. [ ] Native tool surface: `deliverAs × triggerTurn` and hook `session_id` with a Mansio adapter. Acceptance: three tiers each have a test, idle wake carries the full body for `steer`, and `nextTurn` carries no body. 未验证 / unverified
1. [ ] Tag `[mansio:v1 ...]`, escaping and version; skill states each tier. Acceptance: a forged tag in the body fails, a version mismatch degrades, and the id deduplicates. 未验证 / unverified
1. [ ] Wake routing: choose native / hook re-arm / daemon / tmux from `tier_support`; tmux stays non-consuming with a draft check. Acceptance: live Claude and Codex sessions wake; hosts without native wake land on the nextTurn pointer. 未验证 / unverified
1. [ ] Receipts: enqueue ACK is not processed ACK; only `turn/completed` or an explicit echo counts. Acceptance: replay is at-least-once and a crash does not rerun executed side effects. 未验证 / unverified
1. [ ] Matrix parity: every row agrees with section 11; each status carries a test name and measured date; no unverified item says "supported". This document: 未验证 / unverified
