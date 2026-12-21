# Independent audit checklist: three-arm native Claude vs Mansio vs hybrid

Scope: pre-run protocol review and post-run evidence audit for the peer-owned
live experiment branch (`research/claude-native-three-arm`). This branch does
not own live arms and must not cite unmerged evidence in the paper.

## A. Pre-run protocol review (must be committed before live model runs)

- [ ] Protocol commit hash/date and branch/worktree are recorded; working tree
      clean at launch or dirty state recorded.
- [ ] Three distinct arms are defined without conflation:
  - [ ] A: Claude-native Agent Teams/teammate messaging (`Agent(name=...)`,
        native `SendMessage`, native shared task list when available).
  - [ ] B: Claude CLI workers coordinated only via actual Mansio
        Mailbox/Envelope/LocalCas/leases/fencing/ACKs.
  - [ ] C: hybrid native intra-team messages plus Mansio durable
        cross-team/project state.
- [ ] Native semantics are accurate against installed Claude Code v2.1.352:
  - [ ] Agent Teams require `CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS=1` and an
        interactive session; `-p` does not spawn teammates.
  - [ ] Any PTY/tmux use is only a terminal driver; coordination is native
        tools, not generic tmux prompt injection. If arm A cannot run as native
        Agent Teams, it is labeled a fallback/partial arm.
  - [ ] Task tools opt-in (`--tools`/`--allowedTools`/`CLAUDE_CODE_ENABLE_TODO_TOOLS=1`
        or background sessions) is recorded; task visibility/lag risk is noted.
  - [ ] Arm C does not claim native cross-team/nested-team support; cross-team
        state is external/Mansio.
- [ ] Matched controls are explicit and auditable: model alias and reported
      model, exact objective text/hash, tools, system/context settings, budget
      cap method, per-arm concurrency, timeouts, retry policy, seeds if any.
- [ ] Workload is the open-ended GitHub literature review objective (or an
      exact committed variant with rationale/limits), not a toy substitute.
- [ ] Required measurements defined with formulas:
  - [ ] success/correctness (rubric, evidence validation, negative cases)
  - [ ] intervention (human/harness prompts/restarts needed)
  - [ ] recoverability across process/session restart (kill/resume protocol)
  - [ ] multi-project overlap (what state is isolated/shared; concurrency)
  - [ ] task reassignment (trigger, owner change, old-agent late-write handling)
  - [ ] causality/evidence provenance (task/message/artifact links, commit/SHA)
  - [ ] latency, turns, tokens, cost (source: CLI JSON/transcript/gateway
        reported; distinguish client estimate from billed cost)
- [ ] Negative criteria/failure handling predeclared: what counts as arm
      failure, invalid comparison, budget overrun, incomplete recovery, or
      unsupported claim.
- [ ] Raw evidence plan: per-arm run dirs, raw CLI streams/transcripts (with
      secrets and unrelated-session data sanitized), event JSONL, artifacts,
      hashes/SHA256SUMS, abort archives.
- [ ] Independent audit assignment and separation from execution owner.

## B. Post-run evidence audit

- [ ] Source commit(s), dirty flag, CLI version, model alias/reported model,
      exact commands, environment overrides (excluding secrets), and host/time
      captured.
- [ ] Raw transcripts/streams match manifests/hashes and contain no API keys,
      tokens, or unrelated user session data.
- [ ] Real processes/sessions are demonstrated (pids/session IDs/agent IDs,
      transcripts for teammates/workers); no fabricated or canned responses.
- [ ] Arm A exhibits native Agent Teams mechanisms (team config members,
      teammates, native SendMessage/Task calls) or is honestly labeled fallback.
- [ ] Arm B exhibits actual Mansio mailbox rows, claims/leases/fences/renewals,
      atomic ACK/successors, dependencies, and LocalCas artifact resolution.
- [ ] Arm C exhibits both native intra-team and Mansio cross-team/project state
      with clear boundary; no double-counting or hidden orchestration.
- [ ] Matched budget/concurrency is verified from raw usage, not summary claims
      alone; overruns reported, not trimmed silently.
- [ ] Fault/restart/reassignment/overlap experiments match predeclared
      injections; recovery evidence includes old-receipt fencing/stale writes
      where applicable.
- [ ] Task/artifact/evidence provenance chain is reconstructible from raw data;
      citations/commits verified where claimed; unverified items marked.
- [ ] Claude-native advantages and limitations are recorded fairly: e.g.
      zero-setup native task/message UX, integrated teammate transcript/panel,
      interactive steering, but experimental flag, interactive-only spawning,
      one-team-per-session, task visibility/status lag, no durable lease/ACK
      contract, no cross-session shared task list, plain-text cross-session cap.
- [ ] Report separates measured observations from interpretation; no
      statistical or distributed guarantee beyond sample size.
- [ ] Paper integration only after independent review/merge; target files per
      manuscript owner: `docs/RQ_EVIDENCE_MATRIX.md`, `docs/EXPERIMENT_LOG.md`,
      `docs/ARGUMENT_EVIDENCE_MAP.md`, `arxiv/sections/evaluation.tex`,
      `arxiv/sections/related_work.tex`, `docs/PAPER_PLAN.md`.
