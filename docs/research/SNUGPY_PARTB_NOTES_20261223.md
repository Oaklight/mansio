# SnugPy adapter — Part B review fixes (2026-12-23)

Implementation notes for the fixes made after the exact-head review of `1990f38`. Offline tests only; nothing here has run
on lambda10. Amendment 1 (`SNUGPY_AMENDMENT1_20261223.md`) defines the baseline patch.

| # | Fix | Where |
|---|-----|-------|
| 1 | T2-T4 use the T1 workspace and prefix of the same candidate (`ws_key` = hash + scope); T3/T4 timing harness imports the code dir, built-interpreter runs get the P0 environment | `live_backend.Layout`, `plan` |
| 2 | Atomic fsynced `result.json`; torn file is re-run; typed `infra_error:*` is not cached; stale T1 tree replaced; cleanup in `finally` (kept only for a successful T1-T3 or a retryable T2-T4 infra failure) | `LiveBackend.run` |
| 3 | One cap table `tiers.STEP_CAPS`; lease = sum of step caps + per-step grace + margin | `tiers.py` |
| 4 | Job key includes the scope (A1/A2 namespaces); workspace key too | `job_key`, `ws_key` |
| 5 | Patch files named by sha256 of the normalised patch, applied in that order | `prepare`, `patch_digest` |
| 6 | T0 whitelists for cflags/cxxflags/ldflags/configure tokens and patch paths; binary/rename/symlink patches rejected | `hypothesis.py` |
| 7 | `SnugTools.call` never raises; read deny list matches path components, not substrings | `tools_snugpy.py` |
| 8, 15 | Baseline and noise floor come from the P0 measurement (`load_p0_baseline`, `results/snugpy/p0/`), recorded in the `start` event | `oracle_backend.py`, `run_snugpy.py` |
| 9 | Hypervolume coordinates are relative to the run's baseline; frontier dominance uses 4 dimensions (size, startup, RSS, throughput gain) | `analyze_snugpy.py`, `vec4` |
| 10 | `lost_tasks` = dead-lettered or acked-but-unprocessed; `unstarted_at_stop` (pending) and `in_flight_at_stop` (claimed) are reported separately | `Controller.classify_unfinished` |
| 11 | Infra failures are retried (`max_infra_retries`), then `infra_failed`; they never become negative evidence. T4 needs held-out confirmation for every improved dimension | `_on_infra`, `heldout_unconfirmed` |
| 12 | Phase lock: stale/dead-pid pending flag ignored, acquire timeouts; t-table for df 1-30; A4 prompt note | `phaselock.py`, `live_backend.t_crit`, `build_prompt` |
| 13 | Stage D oracle refuses live runs when `unshare -rn` fails; the error burst counts every non-200 status | `stage_d/oracle.py`, `agent_d.py`, `run_d.py` |
| 14 | `prepare` applies `baseline_patch.apply` after `copy_workspace`; the patch record (script sha256, profiles.toml sha256 before/after) must equal the pinned P0 record, else `infra_error:baseline_patch_mismatch`; `run` refuses without a pin | `live_backend.py` |
| 16 | Held-out `EXPECTED` already equals the P0 3.14.9 record (`differ: {}`); a test pins that | `heldout/kernels.py` |

## A4 claimed-hash note
In A4 (no negative evidence) the claim registry stays visible: it prevents duplicate work. A claimed hash reveals that the
hypothesis was tried, not how it ended. The prompt says so. A4 therefore ablates outcomes, not the existence of attempts.

## Known gaps (not fixed here)
- No persistent baseline-ref interpreter exists for T3/T4 (`ctx["baseline_py"]`): P0 deleted its tree. A live pilot must build
  baseline-ref once through the same backend and keep it. A missing path is an `infra_error:baseline_py_missing`.
- Baseline `startup_ms` / `rss_kib` / `throughput` come from the timing harness (`timing_ab`) samples; `metrics.json` has other
  startup and RSS definitions (`startup_ms_median` 21.5 ms, `rss_kib` 7808). Size is the only value taken from `metrics.json`.
- Agents are still threads; one process per agent in live mode is open. No model client exists in the SnugPy runner yet.
- `timeout` exit codes 124/137 are classified as `infra_error:timeout`, so a candidate that really hangs the build never
  becomes a negative record (conservative; revisit once host load is understood).
