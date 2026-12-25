# N=256 post-freeze pin/record — 2026-12-25

Status: **ready for coordinator review; NOT ASSIGNED OR LAUNCHED**.

## Exact assigned pins

- Assigned execution head / `TREE_HEAD`: `40e577cf31b1a0f118e63bcb893ac3f6bfe568cb`
- Full repository tree: `eb54068a4a0e6292c94338cb76a5f6c665aafbae`
- Core `research/core_polling` tree: `c415be96a253bed1cf14eb45932ee6b8ee0d5e27`
- Source tree: `9a42e2171f8ddb2210fe74b96d6255a4355b830d`
- Baseline `research/v1_scale` tree: `b867f9c00e496d1c20ec6e0667626851bb91e2b8`
- Source `PRODUCTION_HEAD`: `2816290b82903cfd32aa70fa558e8bc636d245c8`
- Window tag: `core-readiness-20261225-n3b-n256`
- Final proposed output root: `/var/tmp/pding/a7/raw/core-readiness-40e577cf-c415be96-n3b-n256/`
- `A7_MAX_RUN_S=17280` (24 × (15.67 s stagger + 480 s cap + 120 s post-analysis) + 1,800 s margin = 16,576 s).

## Immutable freeze files

- Manifest SHA-256: `4a30084d1223e48b4a1f3296ca57faea445db73f36f5904e349ce5fd03929e44`
- Split SHA-256: `9089a4e8b81168e0e18112b500fa597a4021794d4417aeab5bd98a846ac551d8`
- The freeze manifest and split are unchanged by this pin record.

## Overlay determination

**Required overlay file list: empty.** The assigned `40e577cf` head already contains every
N3-owned file needed for this freeze, including the amendment, window, manifest, split, and
protocol. No N3 file is copied or changed by the archive plan. The following files were
additionally verified byte-for-byte against the assigned head:

| file | SHA-256 |
|---|---|
| `docs/research/N3_AMENDMENT_N256_20261225.md` | `a518abf6f3f62107a2cbcad949ef8d6f1981b4010fbee5113d19f1c26d54dd04` |
| `docs/research/N3_WINDOW_N256_20261225.md` | `0fcb371e0e2b3dbacd5c3ff7cea8d63225e670de8244a5418f70feb1421c590a` |
| `docs/research/N3_MANIFEST_N256_20261225.json` | `4a30084d1223e48b4a1f3296ca57faea445db73f36f5904e349ce5fd03929e44` |
| `docs/research/N3_SPLIT_N256_20261225.json` | `9089a4e8b81168e0e18112b500fa597a4021794d4417aeab5bd98a846ac551d8` |
| `docs/research/N3_PROTOCOL.md` | `0ea863b955a32aa3302005600508efc437b2a56264597d34bcb8027b806e8349` |

If an archive is instead built from an older head, these five files are the complete N3-owned
overlay set for this freeze; copy them byte-for-byte and verify the hashes above while preserving
the assigned source, baseline, and Core trees. Do not overlay or alter any raw evidence.

## Pre-assignment verification

- `_load_manifest` accepted all 24 exact N=256 cells at the assigned head.
- The combined split contains 48 N3A calibration IDs plus these 24 held-out IDs; all seeds of
  each configuration remain in held-out and no configuration overlaps calibration.
- Source, baseline, and Core tree IDs were checked against `40e577cf`; `TREE_HEAD` must equal
  `40e577cf31b1a0f118e63bcb893ac3f6bfe568cb`.
- The coordinator must still perform the final archive/no-overlap/CI review before assigning A7.

No slot is assigned and no cell is launched by this record.
