# SnugPy flagship protocol — Amendment 1 (2026-12-23): lambda10 environment adaptation of the baseline-ref

Status: written after the first P0 attempt failed, BEFORE any pilot result exists. No verdict definition changes.

## Observation (first P0 attempt, run1)
- Build of production `static-lean` at base `f940dd5` succeeded (2:03 wall, 670 MB /dev/shm). `measure` failed:
  `python3.14 -c 'import asyncio, ssl, sqlite3'` (snugpy_build/metrics.py:448) exits non-zero.
- `static-lean` has `external_libs = "system"` (Debian 12 -dev packages, container debian:bookworm). lambda10 is Ubuntu 22.04;
  `/usr/include` has no `openssl/ssl.h`, `sqlite3.h`, `ffi.h`; no root, no container runtime. Inference (not checked in the
  build log): the build omitted `_ssl`, `_sqlite3`, `_ctypes`. The toolchain env `~/ml_lab/envs/snugpy` has the headers and libs.

## Decision (owner-approved option 1)
In every isolated copied workspace (baseline-ref and all arms), `research/v1_scale/snugpy/baseline_patch.py` changes exactly one
key of `configs/profiles.toml`: `[profiles."static-lean"] external_libs = "system"` -> `"conda"`, and builds run with
`SNUGPY_CONDA_PREFIX=$TC`, `LD_LIBRARY_PATH=$TC/lib` (also when the built interpreter is run, including timing).
- The patch script refuses unless exactly one replacement is possible. Its sha256 and the before/after sha256 of
  `profiles.toml` are written to `baseline-patch.json` per run and must be identical across arms; a mismatch invalidates the run.
- Production `~/projects/snugpy` main is not modified. The frozen base stays read-only; the patch acts on the copy only.
- Compatibility gates (T2 dev list, T4 full regression, abi_smoke, held-out kit, `import ssl/sqlite3` startup metric) are kept.
  A gate that cannot run is a failure, not a skip.
- **Non-production numbers:** absolute `core_stripped_bytes`, `startup_ms` and `rss_kib` come from a conda-linked build and are
  NOT the production release numbers. Only deltas against the same-environment baseline-ref are interpretable. Papers must say so.
- The built interpreter depends on conda shared libs (ssl, sqlite, ffi), so "static" size excludes them. Same for all arms.

## Required follow-up
- `live_backend` must call `baseline_patch.apply(ws)` right after `copy_workspace` and set the env above (to be integrated after
  the Part B review; until then no arm may build).
- `MANIFEST.json` records the patch script sha256 and the `profiles.toml` sha256 after patch.
