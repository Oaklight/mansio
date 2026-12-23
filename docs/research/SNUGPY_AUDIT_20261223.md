# SnugPy audit for the flagship workload (read-only, 2026-12-23)

Scope: `~/projects/snugpy`, branch `main`, commit `f940dd5`, working tree clean at audit time (4.1 GB on disk, mostly ignored `.tmp`/`.cache`; git pack 93 KiB). Nothing in that repository was modified or pushed. All reads were local text reads; no build or test was run for this audit.

## What SnugPy is
A deployable CPython 3.14.9 (pinned: sha256 `e02d9ac2…1e53`, commit `ead82c07…8125`, `configs/versions.toml`) built under named profiles (`configs/profiles.toml`: baseline, size, lto, static, static-lean, jit, jit-size, clang-oz, lean). It keeps the language, the standard library and the C-extension ABI, and removes deployment-only files. Release target: `linux-x86_64`, only `static-lean` is release-approved.

## What exists (inputs for the workload)
- **Build and measure scripts:** `scripts/{fetch,build,test,measure,package,matrix}.sh`, `snugpy_build/{build,metrics,validate,report}.py`; 54 unit tests (`tests/`).
- **Metrics actually defined** (`snugpy_build/metrics.py`, `report.py`): core stripped bytes (launcher plus loaded libpython), installed and archive sizes of headless and nano variants, startup median over 10 runs (hyperfine or a fallback), peak RSS (KiB), eligibility flag (compat gates).
- **Pareto actually defined** (`report.py::_pareto`): over *eligible* profiles only, three minimized dimensions: `core_stripped_bytes`, `startup_ms_median`, `rss_kib`; a row is dominated if another is <= on all three and < on one. **There is no 30/25/35/10 weighting anywhere in the repository** (grep over `*.md`, `*.toml`, `*.py`, `*.json` of snugpy, mansio, the paper repo and the scale repo found none). The weights and which four dimensions they apply to are therefore `未确认`; see protocol section 6.
- **Workloads:** `benchmarks/workloads/{cpu_bound,pure_python,io_bound,agent_task,torch_cuda_check}.py`; `benchmarks/monty_agent`, `benchmarks/warm_worker`.
- **Compatibility gates:** smoke, native ABI check (`scripts/check-abi.sh`), full CPython 3.14.9 regression and `zerodep` suite (`make test-full`), venv/pip, PyTorch CUDA import.

## Historical results and negative results (to be reused as priors, not re-run)
| Item | Result | Source |
|---|---|---|
| `--without-doc-strings` in `static-lean` | Saves ~260 KB core but breaks `import torch` (RRef docstring assert); reverted, docstrings kept | `docs/STATUS_20261221.md` |
| JIT (`jit`, `jit-size`) | CPU-bound -12.1% / -24.7%, pure Python -6.5% / -12.3%, warm agent task +4.5% / +1.5% (worse); agent task never saw active JIT; adds ~3.3-3.8% to core; full regression not run | `docs/research/JIT_20261221.md` |
| `static-lean` after the docstring change | smoke partial (`_tkinter`, `_dbm` missing on the host), ABI pass on one host, OpenSSL symbol floor `OPENSSL_3.4.0` from conda (not portable), full regression NOT run | `docs/STATUS_20261221.md` |
| Profiles on two hosts | host A (0.1.0): core stripped 6.38 MB baseline -> 3.69 MB static-lean (no docstrings); startup 9.3 -> 13.9 ms; host B similar; absolute timings not comparable across hosts | `docs/STATUS_20261221.md` |
| Warm worker pool, Linux sandbox | experimental, not a security boundary | `benchmarks/warm_worker`, `docs/research/SANDBOX_PROTOTYPE_20261221.md` |
| Monty comparison | different design; process-model advantage for short sessions | `docs/research/MONTY_VS_SNUGPY_20261221.md` |
Design rules from `CPython_Size_Optimization_Agent_Plan.md`: preserve the complete upstream stdlib, the ABI and behaviour; source patches are exceptional; never choose a winner by size alone; report the Pareto frontier of size vs startup/runtime/RSS.

## Implications for an agent workload
1. Verification is expensive and real: a candidate needs a build (minutes), a compat gate (minutes for a subset, tens of minutes to hours for the full regression), and noisy timing. V/G is far above 1 and the oracle is the bottleneck.
2. Failure is informative: known negative results (docstrings vs torch, JIT on short tasks) show that "cheap proxy says good, compat gate says no" is the typical trap. The task naturally has positive and negative evidence worth sharing.
3. Hypotheses interact (flag A and flag B), so integration and bisection are real dynamic tasks.
4. Timing is host-sensitive; lambda10 is shared (load 40-70 from other users, A7 pinned to cores 0-11), so timing needs controls (see the protocol).
5. Open release gates (OpenSSL floor, `_tkinter`, `_dbm`, regression on the current config) are properties of the host toolchain, not of agent hypotheses; the experiment treats the baseline build on lambda10 as the reference and records which gates the baseline itself fails.
