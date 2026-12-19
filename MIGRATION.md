# v0 to v1: phased integration gates

Status: **foundation only**. The default branch is not a production-readiness claim.

## Preservation and PR policy

- `archive/mansio-v0`: orphan snapshot of v0 at `c420374`.
- `master`: historical v0 development branch; existing PRs #581, #583, #584 remain targeted here until explicitly triaged. Do not auto-merge them into v1.
- `main`: independent v1 architecture. Never merge `master` wholesale (unrelated histories). Selectively port reviewed interfaces/tests only.
- Preserve existing deployments and releases; do not retarget CI or publish packages until gates pass.

## Gates

1. **P0 runtime**: review agentabi capability contract and runtime test evidence. Separate verified and unsupported operations. Integrate only a narrow adapter boundary.
2. **P0 coordination**: review single-flight, cursor/ACK semantics, crash recovery, duplicate wakes, backpressure loss, supersession, group fanout and fencing. Add deterministic adversarial tests. Minimize implementation before merging.
3. **Independent authentication diagnosis**: isolate token lookup/authorization/request-handling costs from polling/SSE protocol and DB effects. Reproduce 1/100/1000-agent results with bounded load.
4. **Artifact contract reduction**: accept immutable content digest/size/type/reference metadata first; optional local CAS adapter only after integrity, access and lifecycle tests.
5. **Integration/E2E**: real two-way Agent↔Agent, restart/replay, stale-task rejection, burst/loop protection, artifact transfer, desktop resource bounds. Validate full regression suite before any release.

Every merge needs: scoped diff, test evidence, compatibility note, rollback plan, and review. Prefer small PRs and no direct pushes to main beyond initial scaffold.
