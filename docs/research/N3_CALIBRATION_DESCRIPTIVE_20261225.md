# N3A calibration-only descriptive artifact — 2026-12-25

**Scope: `calibration_only_descriptive_no_held_out_no_H_N3.1_claim`**

This is bounded descriptive evidence for the 48 clean N3A calibration cells only.
It contains no fitting, MAPE, Spearman correlation, held-out prediction, H_N3.1/H_N3.2
verdict, scale extrapolation, or superiority claim. The held-out partition did not complete.

## Provenance and reproducibility

- Merged analyzer execution head: `a8e5a051ddd6031dd5faea853679ea81fe9ebd60`.
- Core harness tree: `c415be96a253bed1cf14eb45932ee6b8ee0d5e27`.
- Dedicated read-only subset: `/home/pding/tmp/n3a-b07190c9-cc763f01-calibration48`
  (exactly 48 declared calibration JSONs).
- Subset `SHA256SUMS`: 48 entries; manifest SHA-256
  `a35e02f20a9e8e65d6437e8789f08a621bda7f0f949edd1953ff2e4450250f32`;
  all entries verified with `sha256sum -c --quiet SHA256SUMS` rc=0.
- The original 49-cell evidence root remains untouched at
  `/home/pding/tmp/n3a-b07190c9-cc763f01-evidence/`.
- Artifact JSON: `docs/research/N3_CALIBRATION_DESCRIPTIVE_20261225.json`
  (SHA-256 `238204a36291fb9ad111795a537697954def540b0d82d726e82e19eca75f3639`).
- Analyzer input SHA-256: `9b4a60df7f4a828737f164d24072502831200c6b8be254255bb5a8f87cdba543`.
- Split SHA-256: `e11d9330c309e9499d97a11fff1675064e0e21a7eaf4d98ce2ce90ff9c81be0e`.

Command used (offline only):

```
PYTHONPATH=src:. python3.12 -m research.scale_analysis \
  /home/pding/tmp/n3a-b07190c9-cc763f01-calibration48 \
  --split docs/research/N3_SPLIT_20261225.json \
  --calibration-only --output N3_CALIBRATION_DESCRIPTIVE_20261225.json
```

The command was run from the exact merged `a8e5a051` checkout. The artifact contains
48 per-cell rows, 16 configuration groups, per-cell/input/split hashes, lifecycle
sensitivity, admission, and resource descriptions. It has no `cost_model` or `factorial`
validation section and reports `held_out_cells=0`.

## Descriptive configuration summary

Values are medians across the clean cells in each group; min/max and per-cell values are
in the JSON artifact. Throughput is tasks/s, CPU is ms/verified task, and tail is ms.

| system | N | arrival | history | max_inflight/shard | cells | median throughput | median CPU | median ready p99 |
|---|---:|---|---:|---:|---:|---:|---:|---:|
| `mansio` | 128 | uniform | 0 | 128 | 3 | 44.146 | 26.987 | 3337.630 |
| `mansio` | 256 | uniform | 0 | 128 | 3 | 90.552 | 20.394 | 5008.046 |
| `mansio_elastic_only` | 128 | uniform | 0 | 128 | 3 | 45.386 | 38.799 | 3504.798 |
| `mansio_elastic_only` | 256 | uniform | 0 | 128 | 3 | 90.773 | 28.561 | 4653.530 |
| `mansio_readiness` | 128 | uniform | 0 | 128 | 3 | 44.146 | 32.526 | 5826.551 |
| `mansio_readiness` | 256 | uniform | 0 | 128 | 3 | 88.524 | 38.879 | 6493.530 |
| `mansio_readiness` | 512 | bursty | 0 | 128 | 3 | 158.223 | 29.156 | 5966.075 |
| `mansio_readiness` | 512 | bursty | 20 | 128 | 3 | 158.956 | 29.132 | 5955.774 |
| `mansio_readiness` | 512 | skewed | 0 | 128 | 3 | 40.266 | 52.785 | 95746.499 |
| `mansio_readiness` | 512 | skewed | 20 | 128 | 3 | 40.468 | 52.049 | 95121.810 |
| `mansio_readiness` | 512 | uniform | 0 | 128 | 3 | 171.780 | 28.682 | 6346.300 |
| `mansio_readiness` | 512 | uniform | 0 | 256 | 3 | 165.117 | 27.798 | 6200.387 |
| `mansio_readiness` | 512 | uniform | 0 | 64 | 3 | 168.573 | 27.659 | 6276.372 |
| `mansio_readiness` | 512 | uniform | 20 | 128 | 3 | 166.814 | 28.702 | 6208.783 |
| `mansio_readiness_only` | 128 | uniform | 0 | 128 | 3 | 44.098 | 34.938 | 5838.697 |
| `mansio_readiness_only` | 256 | uniform | 0 | 128 | 3 | 81.931 | 43.207 | 7145.029 |

## Fail-closed evidence

Using the preserved 49-cell root with the merged analyzer:

- Default full analysis returned rc=1 and created no summary JSON.
- `--calibration-only` also returned rc=1 and created no summary JSON.
- Both rejected the failed cell for `missing n3_cost schema_version=1`; no held-out
  values or fitted metrics were produced.
- The separate 48-cell subset is the only input to the descriptive artifact above.

## Bounded interpretation

These tables describe only the clean calibration configurations. They do not establish
held-out prediction, N>256 scaling, N=512 matched-baseline feasibility, N=1024
feasibility, global-128 admission, or any comparative/superiority claim.
