# N2 overlapping coordination — formal evidence outcome

Status: **formal deterministic run complete on lambda10; negative performance
results retained**.  Preregistration: `41a3589a3eee58ac1b1b2044ab3be6240117ecd1`
(tree `fcb08b015fc4dcb5201329f4a7d2a03dac55e221`).  Slot tag:
`n2-725-41a3589a`.  Coord-core reported return code 0 at
`2026-12-25T19:28:17Z`; `logs/run.log` ends with `N2_RUN_OK`.

## Outcome

The frozen protocol produced **60 trials** with `stopped_early=false`:
core 50, skewed 5, and disjoint-pool 5.  The membership, dependency/release-edge,
and cross-process single-flight probes passed.  The analyzer records
**H_N2.1, H_N2.2, H_N2.3, and H_N2.4 supported on lambda10**.  Compliant arms
had zero isolation violations; the intentional `minimal_global` control had
isolation violations in 10/10 core trials, as expected.

This is a bounded deterministic SQLite/process result, not a model-quality,
provider-fairness, multi-host, or universal scheduling claim.  The disjoint
control uses 12 agents (four per project), so its global worker count differs
from the six-agent overlapping graph; it is an isolation control, not a
global-capacity equivalence claim.

## Negative fairness/performance evidence — retained

Medians from `analysis/summary.json` for the 10 core cells per arm:

| Metric | enforced | minimal_project | paired median delta (enforced − minimal) |
| --- | ---: | ---: | ---: |
| CPU ms | 110.6200 | 77.2705 | +29.0262 |
| verified tasks/s | 125.6466 | 134.9726 | -6.6076 |
| wait p95 ms | 42.7762 | 30.9992 | +5.7290 |
| max project starvation gap ms | 26.5339 | 21.9998 | +4.7153 |

The enforced arm did not show the preregistered stable advantage.  Individual
paired deltas are retained in the summary; the median CPU cost was higher,
throughput lower, wait p95 higher, and starvation gap larger.  The historical
**H3 falsified** result and the prior fairness/CPU/tail/bursty negative results
in `research/rq2_matched_baseline/README.md` and
`docs/research/RQ2_OVERLAP_FAIRNESS_AUDIT.md` are unchanged.

## Preserved preflight failure

Attempt 1 failed before any cell with return code 1 because lambda10's default
Python 3.10 could not import `typing.Self`.  The original traceback is preserved
verbatim in `logs/run_attempt1_py310.log`; it was not overwritten or treated as
a scientific result.  The successful rerun used the coordinator-specified
Python 3.12 interpreter.  The actual command script is preserved as
`run_n2.sh`; the exclusive slot wrapper and coordinator environment were
supplied externally by coord-core.

## Evidence layout and hashes

The files below are byte-identical copies from the independently verified
read-only copy at `/home/pding/tmp/a7-verify/n2/`.  Original lambda10 paths are
under `/var/tmp/pding/a7/raw/n2-725-41a3589a/`; the copies do not overwrite the
original A7 artifacts.  `analysis/SHA256SUMS.original` is preserved verbatim from the
run (the suffix keeps CI from interpreting its run-layout paths).  The repository-root `SHA256SUMS` covers this directory's layout.

| Artifact | Repository path | SHA-256 |
| --- | --- | --- |
| `core raw` | `raw/core.json` | `9b1c9cd1023215ddf5ca5571cd85b6582d427cb508279269d46f2fb61d948c9a` |
| `skewed raw` | `raw/skewed.json` | `21704b35810eda08e737c37203fa7b24d661d700125e893fec454ba9633e8127` |
| `disjoint raw` | `raw/disjoint.json` | `4e90a0cccb5dd74c95ca40efa36ca4b0ec87490c64bf65c287c5bbf7b6b119ad` |
| `probes` | `probes/probes.json` | `105b5df39aeeacfea3aa279b58a461ba09b5da212c9a967f0225612b5cfe5e3b` |
| `summary` | `analysis/summary.json` | `95660fe4ab1108a284686618b304e50702c6ce921c124fe472b3e9e715477aa1` |
| `preflight log` | `logs/run_attempt1_py310.log` | `b477867e2686939fe6576ee68b369ff4ccf037b12bd1cc5005d75e2809749e3a` |
| `run log` | `logs/run.log` | `220cea0f4d8d71d37d138964f75f88de7b31888a094fb2baa62131aa4fa1c72d` |
| `command script` | `run_n2.sh` | `0b376019e32ba563da49964f01c6048255764b7fd817833db0a7710b5b3ad60a` |
| `original manifest` | `analysis/SHA256SUMS.original` | `d6ce9c09b272cd50590f454a4e233eb9d0ac4aa6729816e2b83a6385de33393e` |

The raw summary's absolute `raw_paths` and `raw_sha256` fields remain intact as
provenance.  No rates, prices, credentials, tokens, or secrets are included.

## Reproduction boundary

Use the frozen commit/tree and the coordinator-assigned exclusive A7 wrapper;
do not run `run_n2.sh` as a standalone launch authorization.  The protocol in
`research/overlap_model/PROTOCOL.md` remains the historical pre-data freeze.
Offline smoke artifacts under `results/offline-smoke/` are development evidence
only and are not substitutes for this formal run.
