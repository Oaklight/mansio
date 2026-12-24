# SnugPy experiment base freeze (lambda10, 2026-12-23)

Status `已验证` (method: git rev-parse, tarball sha256 check done by SnugPy's own `fetch`, manifest recomputation, write test; scope: the directory below).
- Directory (lambda10 only): `/var/tmp/pding/snugpy-flagship/base/`, made read-only with `chmod -R a-w` after the manifest was written (a write test returns `Permission denied`).
- `snugpy/`: clone of `~/projects/snugpy` commit `f940dd53d16315c5a055e9252037a7c6627c683c` (tree `55d4193f563c110c5054b32b135f336723ce38ea`, equal to the local tree), detached, clean at freeze. Production `main` was only read locally (a git bundle was written outside the repository); it was not modified, pushed or built.
- `snugpy/sources/archives/`: CPython 3.14.9 tarball, sha256 `e02d9ac21cebda6e46435369744a92c65cc7cd8669697694122cf97ffacd1e53` (equals `configs/versions.toml`). `sources/cpython-3.14.9/` extracted; `sources/zerodep-v2026.11.20/` at commit `9f872e8d652272c34600b9fda6448fe4fd4436c3`.
- `MANIFEST.sha256`: 5,588 file hashes (excluding `.git`), sha256 of the manifest `b71cb429f5933e6bb01d6b9fc9722e0128fcf31b2b2f8606fa48873842c16955`. 161 MB of sources.
- Toolchain (shared, read-only use): `/homes/pding/ml_lab/envs/snugpy` (gcc, clang, lld, make; no ccache). Python for the harness: `/homes/pding/ml_lab/envs/pyco/bin/python3.12`.
- Builds and workspaces never write here: each candidate gets its own copied workspace and build tree on `/dev/shm` (see SNUGPY_HOST_NOTES_20261223.md).
- No build, no test run and no model call was made for this freeze. The tarball download from python.org by lambda10 was the only network use.
