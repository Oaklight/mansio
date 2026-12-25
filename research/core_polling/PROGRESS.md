# Core readiness work log

## 2026-12-25 — implementation and offline verification

- Production base started at `4bed0dd4`; failed #656 inspected as a negative
  result. Its measured small-N CPU/task regression was 2.1–2.3x on the earlier
  measured head, not a newly measured property of this implementation.
- Core ownership split implemented: shared read-only hints in
  `readiness.py`; claim/ACK/release remain in merged elastic workers.
- Core PR: https://github.com/Oaklight/mansio/pull/690 ; merged at
  2026-12-25T10:58:57Z as `d3c9e41bd7da1ccadf5bc9b3b615d7eac2f7833a`.
  Exact merged-main remote CI run `51774225766` passed.
- Evidence-integrity PR #696 later merged as
  `01856df3ca02bd3046a9166246bdb99a19f26e34`; production src tree remains
  `bc61bbd51d74b6bfb82be8f2211359e488412cac`, baseline harness tree is now
  `fd96b3f451a9870a1a08b8dcec103544c25b8308`. New main CI run `51778971304`
  passed at 2026-12-25T11:39:33Z (run `51778971304`).
- Exact rebased production head: `90f6646c` on `7055e69d` (#687 merged).
  Remote PR #690 `verify` and GitGuardian checks both passed at 2026-12-25T10:49:41Z.
  At that point the PR remained unmerged while E0b ran to avoid a stale-head
  abort; it was merged only after remote checks passed and the hold was lifted.
- Exact-head offline results: 287 passed/1 skipped for `tests/`; 70 targeted
  integrated tests; 41 targeted tests on each of Python 3.11/3.13; CI-pinned
  Ruff, 25 artifact manifests, and secret scan passed.
- Real combined-source tiny smoke: 192/192 tasks, 32 agents, 8 projects, zero
  wrong results/dependency violations; stale ACK rejected and current receipt
  preserved; FULL WAL and clean thread shutdown verified. This is not scale or
  CPU evidence.
- Disclosed initial failure: one broader run failed
  `test_mailbox_overlap_8x3_full_e2e` because equal-millisecond `RunResult.ts`
  values changed stage ordering. The overlap file then passed 18/18 and the
  final exact-head full suite passed. The initial failure remains recorded;
  it is not relabeled as a proven product defect or erased by the rerun.
- Commit hook note: machine-global pre-commit referenced a missing runtime and
  no `.pre-commit-config.yaml` exists in HEAD or origin/main. Commit used
  `--no-verify`; intended checks were run directly and remote CI is required.

## Formal-run hold and invalid/aborted evidence

- No lambda10 cell for this readiness branch has been launched or queued.
- The hotpath K campaign released its slot after K=2 non-clean completion and
  K=4 malformed-output integrity failure; K=1 did not run. Those cells are not
  readiness results.
- E0's immediate window was assigned to exact head
  `2d0a9fd741e44dc090388cb2ffe6faddb89ec7f2`, but E0 was aborted at
  2026-12-25T10:45:57Z (`rc=143`, `ABORTED_STALE_HEAD`) after #687 changed the
  production scheduler. Normal stale-head cell passed; crash was interrupted;
  pause did not start. This is not a campaign pass.
- E0b launched at 2026-12-25T10:51:29Z on exact head
  `5d3290b19cc8612434f968c2cc21cdc1bded59da` (prelaunch main `e8d5a5eb`).
  Its actual end and a subsequent explicit assignment are still required.
- E0b ended at 2026-12-25T10:53:43Z rc=0; its three pinned-head cells passed,
  but it is not readiness-integrated validation. A7 is free; no readiness
  window has been assigned.
- Next-window assignment is still required. `PROTOCOL.md` is prospective until
  its harness SHA, fresh seeds, bounds, and coordinator window are frozen.

- E0c ended at 2026-12-25T11:13:33Z rc=0 on `6c05f269`; a separate authorized
  cleanup pilot ended at 11:33:10Z rc=0. Neither is readiness-integrated scale
  evidence. Core remained unlaunched/unqueued pending live lock verification,
  a frozen matched harness PR, and a later explicit window.
- Canonical runner offline guards: 13/13 passed after fixing /proc/locks
  decimal-inode parsing; full nested src and research/v1_scale working-tree
  hashes match their Git pins. Harness-branch full suite: 300 passed/1 skipped.
