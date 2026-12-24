# SnugPy P1 — Amendment 5 (2026-12-24): short oracle TMPDIR; AF_UNIX path length is a host fault, not a negative result

Status: prospective amendment before any gate evaluation. `p1_matrix.py` unchanged (pin `dcec2b00…`); no gate, threshold,
budget, arm, prompt (v2), list or verdict change.

## Evidence that triggered it
- In `p1b-cells3` (adapter `54c1ae0`, prompt v2), all T2 jobs of the A3 and A4 cells failed on `test_re`
  (`OSError: AF_UNIX path too long` from `multiprocessing.forkserver.listener.bind`), while A1/A2 T2 jobs passed.
- Reproduction with the **baseline-ref interpreter** (not a candidate) on the full 42-module T2 dev list with `-j2` and
  `TMPDIR=/dev/shm/snugpy-flagship/p1/job-ws-<hash>/tmp`: `test_re` fails with the same error; the same command with a
  20-character `TMPDIR` (`/dev/shm/sn-<8hex>`) → 42/42 SUCCESS. Cause: the deep `/dev/shm` workspace path as TMPDIR puts the
  forkserver AF_UNIX socket over the OS path limit for that test. It is an environment/path-length artifact, not a candidate
  incompatibility (the two A4 candidates failed identically; the A2 candidate from the same proposal hash passed T2 in `p1b-cells3`).
- The dev list file is still marked DRAFT; P0 validated it with 3 successful runs on baseline-ref at the shorter P0 path.
  The list itself is unchanged.

## Change (adapter only)
1. `live_backend.Layout.tmp` is now a short per-workspace directory `/dev/shm/sn-<sha256(work)[:8]>` (≤ 20 chars), created at
   T1 in `prepare()` and removed in `cleanup()` with the workspace; every oracle step env (`env_for`, `run_env_for`,
   `timing_env_for`) uses it as TMPDIR.
2. `LiveBackend._host_fault` returns infra class `host:path_too_long` for "AF_UNIX path too long" / "File name too long", so
   such an environment error is never shared as negative evidence (G9).

## Data status
- `p1b-cells3` (all cells) ran under the deep TMPDIR and is **pre-amendment evidence only**: A1/A2 completed, A3/A4 had their
  T2 rejects caused by this environment fault. None of these cells count toward P1 gates. Rerun as `p1b-cells4` under this
  amendment. No gate or readout was evaluated before this amendment.
