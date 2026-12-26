# W2C post-freeze pin and archive record — 2026-12-26

Status: **frozen_pending_A7_assignment; NOT LAUNCHED**. This record freezes the exact reviewed execution head and verified lambda10 base archive. It does not assign A7, call `slot.sh`, create the raw output root, or run a cell.

## Exact frozen pins

- Execution head / `TREE_HEAD`: `4b552ad9a227fa7c8a99347456123116cfe3c24b` (merged #761; verify and GitGuardian green).
- Execution-head full repository root tree: `7b0c18eeb36b5871018a59aa108fb8739a6e3bc7`.
- Production `PRODUCTION_HEAD`: `2816290b82903cfd32aa70fa558e8bc636d245c8` (unchanged and ancestral).
- Source `src/mansio_v1`: `9a42e2171f8ddb2210fe74b96d6255a4355b830d`.
- Baseline `research/v1_scale`: `6505a5b9d9a26616c1d6d5c3a805515a254279b3`.
- Core `research/core_polling`: `5e345ea3449077717f2240f9b921428608718f28`.
- Window tag: `core-readiness-20261226-w2c-matched-resource`.
- Execution mode: `paired_blocks`; 38 cells in 19 adjacent distinct-arm/shared-config pairs.
- Output root (absent, not created): `/var/tmp/pding/a7/raw/core-readiness-2816290b-5e345ea3-w2c-matched-resource/`.
- Base archive: `/var/tmp/pding/a7/trees/core-w2c-4b552ad9`.
- External overlay verification report: `/var/tmp/pding/a7/trees/core-w2c-4b552ad9-overlay-verification.json`.
- Outer bound: `A7_MAX_RUN_S=21600`; recomputed worst case 17,618 s, margin 3,982 s. `A7_MAX_WAIT_S=14400`.

## Fresh-seed and no-overlap recheck

At `2026-12-26T10:12:57Z`, seeds `20270700–20270707` had:

- no references outside the three W2C proposal documents in current main or all local Git history;
- no GitHub issue/PR search matches;
- no matches in the checked lambda10 `/var/tmp/pding/a7/raw` and `/var/tmp/pding/a7/trees` paths;
- no active matching Mansio process on lambda10.

The output root and archive path were both absent before archive creation. The output root remains uncreated. Repeat seed/no-overlap/output-root checks immediately before any explicitly assigned launch. No seed or configuration changed after seeing data; no W2C cell has run. The suggested `20270600–20270607` range was rejected because `20270600`, `20270601`, and `20270602` already occur in `tests/test_core_polling_runner.py` from #755; old W2 seeds `20270500–20270507` are also excluded.

## Base archive creation and independent verification

The base archive was streamed directly from `git archive 4b552ad9a227fa7c8a99347456123116cfe3c24b` to the previously absent lambda10 path. `TREE_HEAD` contains the full execution head and no `.git` exists.

Independent Git-object reconstruction, excluding only root `TREE_HEAD` and root `SHA256SUMS`, matched:

| tree | verified SHA |
|---|---|
| Full execution-head root | `7b0c18eeb36b5871018a59aa108fb8739a6e3bc7` |
| `src/mansio_v1` | `9a42e2171f8ddb2210fe74b96d6255a4355b830d` |
| `research/v1_scale` | `6505a5b9d9a26616c1d6d5c3a805515a254279b3` |
| `research/core_polling` | `5e345ea3449077717f2240f9b921428608718f28` |

Root `SHA256SUMS` contains **1,653 entries**, covering every base payload file including `TREE_HEAD` and 29 nested research `SHA256SUMS` files, with no missing or extra paths. Independent SHA-256 recomputation and `sha256sum -c` passed all 1,653 entries.

- Base root `SHA256SUMS` SHA-256: `ab001c7343c2fa2e67b486734295e0a6700e685371fe9a826db8f6075cbd7bd1`.
- `TREE_HEAD` SHA-256: `ec7321de589742781f853e6b280e32f9fe7a05a89ff09fc29e7a810a7312b4ff`.
- Base inventory: 1,653 payload files plus root `SHA256SUMS` (1,654 regular files), zero symlinks, zero `.git` directories, zero `__pycache__` directories.

The archive-local merged runner accepted the W2C manifest as `paired_blocks`, 38 cells/19 valid pairs, with effective `MANSIO_V1_LOCAL_WRITE_ADMISSION=1`, every cell `local_write_admission=True`, baseline `6505a5b9…`, and production `2816290b…`/`9a42e217…`. Validation used isolated bytecode-disabled Python; the archive fingerprint was identical before and after (`fcbdb4382801cf26c4241ca7884167eee69d52175bfcd5dbc4a7d3a051b5b4d4`), and zero caches were created. No cache cleanup was necessary for W2C.

## Freeze-file identity at execution head

The following prospective W2C files are byte-identical to `4b552ad9` in the verified base archive:

| file | base SHA-256 |
|---|---|
| `docs/research/CORE_MATCHED_RESOURCE_W2C_MANIFEST_20261226.json` | `5397143c6cf073c28a6ccf738338e9063e4e349080c53cd8eb16472a16d80955` |
| `docs/research/CORE_MATCHED_RESOURCE_W2C_SPLIT_20261226.json` | `6d84dcb28b67dae22ae5dd1c2ccddb2fb71be2b0e647247222740bd2c5818d56` |
| `docs/research/CORE_MATCHED_RESOURCE_W2C_PROTOCOL_20261226.md` | `4245a3173378c3de1e1070db3ccc5361c2f656d5887f79052619aafe3ce3d10f` |

The post-freeze docs PR updates only the manifest/protocol status, execution/archive/decision fields and adds this record. Those later documentation bytes are **not** represented as already present in the base archive; the external overlay report records their final hashes and the final archive content tree.

## Documentation overlay determination and launch hold

**Base-archive overlay at initial verification: empty.** The final documentation overlay is verified separately in `/var/tmp/pding/a7/trees/core-w2c-4b552ad9-overlay-verification.json`; the base hashes above remain the execution-head identity, not a claim that overlaid documentation has the same root hash.

Before any launch, the coordinator must compare the assigned launch archive with this record. The complete final overlay is limited to these non-executable W2C documentation files:

- `docs/research/CORE_MATCHED_RESOURCE_W2C_MANIFEST_20261226.json` — final SHA-256 `1015041121c4b91baf70665d0de03100bef6d10416db159fa115548fa45c3658`;
- `docs/research/CORE_MATCHED_RESOURCE_W2C_PROTOCOL_20261226.md` — final SHA-256 `a2926ce6b9f11f8a3286ef07f12fef3ba79cacc11a84651397eb41778ef7d215`;
- `docs/research/CORE_W2C_FREEZE_PIN_4B552AD9_20261226.md` — this record; its final hash is reported in the PR and external overlay report, not embedded recursively.

`CORE_MATCHED_RESOURCE_W2C_SPLIT_20261226.json` is unchanged from base SHA-256 `6d84dcb28b67dae22ae5dd1c2ccddb2fb71be2b0e647247222740bd2c5818d56` and needs no overlay. Copy only the explicitly listed final documentation files byte-for-byte, record their final hashes and the final content tree in the external report, and recompute root `SHA256SUMS`. Executable `src/mansio_v1`, `research/v1_scale`, and `research/core_polling` must remain byte-identical to the pinned trees. No raw evidence, N3 file, historical manifest, code file, rate, or secret may be overlaid.

## Accepted disclosure and remaining assignment gate

Coord-science **ACCEPT** of the disclosed ACK retry asymmetry is carried forward for this system-level comparison: legacy/threaded broad `sqlite3.OperationalError` retry versus production Elastic lock/busy-only retry. No retry code changed and no equal-policy claim is made. Legacy baseline in-flight work is unbounded; candidate `max_inflight=128` is per shard, with global upper bound 1024 across eight shards.

The LWA guard itself is merged in #761: effective environment exactly `1` before output, strict pre-cell cell/ArmConfig booleans, published JSON identity and strict JSON true checks, pair equality, immediate fail-closed partner/next-pair stops, and separate no-clobber `.lwa_guard.json` sidecars plus in-memory `lwa_guard` metadata. Raw published JSON is not rewritten. The future launch wrapper must still visibly export `MANSIO_V1_LOCAL_WRITE_ADMISSION=1` for both arms and pass launch-time verification.

A4/A5/W1f/W1j/W2/N3A/N3B negative and incomplete outcomes remain unchanged. X1/X4 remain mandatory, X2 primary, and X3 measured/disclosed under prospective A3; no historical failed verdict is rewritten.

**Remaining gate:** explicit coord-science/coordinator A7 assignment after final PR/archive/overlay review and launch-time no-overlap/no-clobber/LWA-wrapper checks. Until then: frozen, not launched.
