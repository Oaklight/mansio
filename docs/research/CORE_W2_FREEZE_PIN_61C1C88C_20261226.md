# W2 post-freeze pin and archive record — 2026-12-26

Status: **frozen_pending_A7_assignment; NOT LAUNCHED**. This record freezes the exact reviewed execution head and verified lambda10 base archive. It does not assign A7, call `slot.sh`, create the raw output root, or run a cell.

## Exact frozen pins

- Execution head / `TREE_HEAD`: `61c1c88c22ddf7849d65002d84249f714abfae43` (merged #757; verify and GitGuardian green).
- Full repository root tree: `4d5d8f128ca8eddc5dc21c4fcba6234b749f0bb0`.
- Production `PRODUCTION_HEAD`: `2816290b82903cfd32aa70fa558e8bc636d245c8` (unchanged and ancestral).
- Source `src/mansio_v1`: `9a42e2171f8ddb2210fe74b96d6255a4355b830d`.
- Baseline `research/v1_scale`: `6505a5b9d9a26616c1d6d5c3a805515a254279b3`.
- Core `research/core_polling`: `c17dae3fa9431a6fd52bce3bcf5b6a26467dc305`.
- Window tag: `core-readiness-20261226-w2-matched-resource`.
- Execution mode: `paired_blocks`; 38 cells in 19 adjacent distinct-arm/shared-config pairs.
- Output root (absent, not created): `/var/tmp/pding/a7/raw/core-readiness-2816290b-c17dae3f-w2-matched-resource/`.
- Archive: `/var/tmp/pding/a7/trees/core-w2-61c1c88c`.
- Outer bound: `A7_MAX_RUN_S=21600`; recomputed worst case 17,618 s, margin 3,982 s. `A7_MAX_WAIT_S=14400`.

## Fresh-seed and no-overlap recheck

At `2026-12-26T07:02:45Z`, seeds `20270500–20270507` had:

- no references outside the three W2 proposal files in current main or all local Git history;
- no GitHub issue/PR search matches;
- no matches in the checked lambda10 `/var/tmp/pding/a7/raw` and `/var/tmp/pding/a7/trees` paths;
- no active matching Mansio process on lambda10.

The output root and archive path were both absent before archive creation. The output root remains uncreated. Repeat seed/no-overlap/output-root checks immediately before any explicitly assigned launch. No seed or configuration changed after seeing data; no W2 cell has run.

## Archive creation and independent verification

The base archive was streamed directly from `git archive 61c1c88c22ddf7849d65002d84249f714abfae43` to the previously absent lambda10 path. `TREE_HEAD` contains the full execution head and no `.git` exists.

Independent Git-object reconstruction, excluding only root `TREE_HEAD` and root `SHA256SUMS`, matched:

| tree | verified SHA |
|---|---|
| Full root | `4d5d8f128ca8eddc5dc21c4fcba6234b749f0bb0` |
| `src/mansio_v1` | `9a42e2171f8ddb2210fe74b96d6255a4355b830d` |
| `research/v1_scale` | `6505a5b9d9a26616c1d6d5c3a805515a254279b3` |
| `research/core_polling` | `c17dae3fa9431a6fd52bce3bcf5b6a26467dc305` |

Root `SHA256SUMS` contains **1,648 entries**, covering every payload file including `TREE_HEAD` and 28 nested research `SHA256SUMS` files, with no missing or extra paths. Independent SHA-256 recomputation and `sha256sum -c` passed all 1,648 entries.

- Root `SHA256SUMS` SHA-256: `b92e5cc542b4f9fac9c08825dced764d0289e9c25023f08a44a9e884d3a6fa40`.
- `TREE_HEAD` SHA-256: `5da1001374036d0b90b33eee1f1a870e75ee6ca03d035adabeacd81f64786c2c`.
- Final inventory: 1,648 payload files plus root `SHA256SUMS` (1,649 regular files), zero symlinks, zero `.git` directories, zero `__pycache__` directories.

The archive-local runner accepted the W2 manifest as `paired_blocks`, 38 cells/19 valid pairs, with baseline `6505a5b9…` and production `2816290b…`/`9a42e217…`. That import created seven Python cache files despite the environment setting; only those identified cache files/directories were removed. Full Git-tree and all-file checksum verification was repeated after cleanup and passed. No checksummed payload changed.

An initial archive streaming command failed because the remote heredoc consumed stdin; its empty directory was inspected and removed before the successful stream. Independent verifier bugs (text/bytes object IDs) were corrected before the matching result above. These setup/validation errors are disclosed; no failed check is represented as a passing archive or benchmark.

## Freeze-file identity at execution head

The following files are byte-identical to `61c1c88c` in the verified base archive:

| file | SHA-256 |
|---|---|
| `docs/research/CORE_MATCHED_RESOURCE_W2_MANIFEST_20261226.json` | `a56650fec8e9779ae6526fd20a981aef81e744a751e47b506ae16b96599fbed1` |
| `docs/research/CORE_MATCHED_RESOURCE_W2_SPLIT_20261226.json` | `ab13db00b735bedbdc91b97ab55ec5f9e0a1f92f4dbc3006fe74d42218351284` |
| `docs/research/CORE_MATCHED_RESOURCE_W2_PROTOCOL_20261226.md` | `433f4df64c3ac828da64ff6849c75abe117f56e79e35b41e6e362b94615c2c2d` |

The post-freeze docs PR updates the manifest/protocol status, execution/archive/decision fields and adds this record. Those later documentation bytes are **not** represented as already present in the base archive; the external overlay report records their final hashes and the final archive content tree.

## Overlay determination and launch hold

**Base-archive overlay at initial verification: empty.** The final documentation overlay is verified separately in `/var/tmp/pding/a7/trees/core-w2-61c1c88c-overlay-verification.json`; the base hashes above remain the execution-head identity.

Before any launch, the coordinator must compare the assigned launch archive with this record. If the later post-freeze docs PR is used, the complete overlay is limited to these non-executable W2 documentation files:

- `docs/research/CORE_W2_FREEZE_PIN_61C1C88C_20261226.md` (this record; its hash is reported in the PR and external overlay report, not embedded recursively);
- `docs/research/CORE_MATCHED_RESOURCE_W2_MANIFEST_20261226.json` — SHA-256 `94f18132184ae42666917e5b58deb7805d16921b0a3af1478b844a9c018898c1` (also in the external overlay report);
- `docs/research/CORE_MATCHED_RESOURCE_W2_PROTOCOL_20261226.md` — SHA-256 `ee1a5bdbb9be17df895f162ed40d76873b3a1755aa7140d950f199f18555d04b` (also in the external overlay report).

`CORE_MATCHED_RESOURCE_W2_SPLIT_20261226.json` is unchanged from the base hash above and needs no overlay. Copy only the explicitly listed final documentation files byte-for-byte, record their final hashes in `/var/tmp/pding/a7/trees/core-w2-61c1c88c-overlay-verification.json`, and recompute root `SHA256SUMS`. Executable `src/mansio_v1`, `research/v1_scale`, and `research/core_polling` must remain byte-identical to the pinned trees. No raw evidence, N3 file, historical manifest, code file, rate, or secret may be overlaid.

## Accepted disclosure and remaining assignment gate

Coord-science **ACCEPTED** the disclosed ACK retry asymmetry for this system-level comparison: legacy/threaded broad `sqlite3.OperationalError` retry versus production Elastic lock/busy-only retry. No retry code changed and no equal-policy claim is made. Legacy baseline in-flight work is unbounded; candidate `max_inflight=128` is per shard, with global upper bound 1024 across eight shards.

A4/A5/W1f/W1j/N3A/N3B negative and incomplete outcomes remain unchanged. X1/X4 remain mandatory, X2 primary, and X3 measured/disclosed under prospective A3; no historical failed verdict is rewritten.

**Remaining gate:** explicit coord-science/coordinator A7 assignment after final PR/archive/overlay review and launch-time no-overlap/no-clobber checks. Until then: frozen, not launched.
