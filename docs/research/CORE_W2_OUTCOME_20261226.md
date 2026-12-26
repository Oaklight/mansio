# W2 outcome — negative/incomplete evidence (2026-12-26)

Status: **post-run negative/incomplete outcome plus execution/guard failure (LWA omission); equal-LWA comparability invalid for all 20 executed cells; preserved raw/frozen evidence; no retry, relaunch, retune, or comparative PASS**. The exclusive W2 window ended `rc=1` at `2026-12-26T07:44:07Z`. The frozen manifest, protocol, split, freeze record, N3 records, historical results, archive, and raw evidence are unchanged by this outcome record.

## Window and evidence identity

- Frozen protocol: `docs/research/CORE_MATCHED_RESOURCE_W2_PROTOCOL_20261226.md`; freeze record: `docs/research/CORE_W2_FREEZE_PIN_61C1C88C_20261226.md`.
- Execution head / `TREE_HEAD`: `61c1c88c22ddf7849d65002d84249f714abfae43` (merged #757). Outcome documentation base: `8d972c703c84031b0baef43aa4f41c364b84044a` (merged #758), root tree `07b88550edc65e311e28b013e8516638fc0b5bd3`.
- Window tag: `core-readiness-20261226-w2-matched-resource`; slot start `2026-12-26T07:26:08Z`, end `2026-12-26T07:44:07Z`, `rc=1`.
- Raw root: `/var/tmp/pding/a7/raw/core-readiness-2816290b-c17dae3f-w2-matched-resource/`.
- Local read-only evidence copy: `/home/pding/tmp/w2-61c1c88c-evidence/`.
- The raw root contains 20 cell JSONs, `work/`, `launch.sh`, `window.log`, `slot_entry.txt`, and `SHA256SUMS`. The manifest has **787 payload entries**; including the manifest itself there are 788 raw files. The local copy independently verified exact coverage and every one of the 787 hashes, with no missing or extra payload paths.
- Raw `SHA256SUMS` SHA-256: `83f99298b9e4727ba47377c9f50dc0a409aca27aabc8324eb2d3578fd16ca356` (same locally and remotely). The additional local `OUTCOME.md` is a derivative analysis artifact and is **not** covered by that original raw manifest; its hash is reported with the outcome PR.

## Execution and stop

- Planned: 38 cells in 19 adjacent pairs. Executed: **20 cells**; not executed: **18 cells**.
- All **18/18 N=64 preflight cells** were clean: nine baseline/candidate pairs covering normal, crash, and pause faults with seeds `20270500–20270502`; every cell verified `768/768` with no protocol issues.
- The next pair was N=2048, seed `20270503`, normal arrival. The legacy `mansio` baseline returned `status=ok` but `protocol_clean=false`, `end_reason=infeasible_early` at `60.05535006523132 s` (the 60-second early-stop path, not the 300-second cap). Under `paired_blocks`, the candidate partner was still attempted once: `mansio_readiness` returned `status=ok`, `protocol_clean=true`, `end_reason=drained`, and verified `24576/24576`.
- The runner then stopped before the next pair and exited `rc=1`. Thus 19 of the 20 executed cells were clean and one was non-clean. No later N=2048 seeds, N=4096 cells, or scale crash/pause cells ran.

## Exact failed-pair measurements

The two cells have the same workload seed/configuration except for the declared arm resources. Values below are read from the preserved JSON; latency histograms retain their bucket-edge meaning.

**EXECUTION/GUARD FAILURE — equal-LWA comparability is invalid for all 20 executed cells.** The preserved launch script contains no `MANSIO_V1_LOCAL_WRITE_ADMISSION` export, so the intended common gate was not established by the launch guard. The baseline JSON records `cell.local_write_admission=false`, while the candidate JSON records `true` and its cell ID ends in `-lwa1`. This is a protocol execution/guard failure, not a valid equal-LWA comparison: no equal-LWA comparative, superiority, or promotion claim is valid for any of the 20 executed cells, including the 18 clean preflight cells and the clean candidate partner. The raw evidence and frozen documents are preserved, not rewritten or relabeled as a PASS. Any future comparison requires prospective launch/guard verification of the gate for both arms and fresh cells/seeds; no retry or relaunch is authorized by this outcome.

| metric | legacy `mansio` baseline | `mansio_readiness` candidate partner |
|---|---:|---:|
| cell status / protocol clean | `ok` / **false** | `ok` / **true** |
| end reason | `infeasible_early` | `drained` |
| final DB status | `pending=7370`, `claimed=3` | `acked=24576` |
| verified / missing rows | **0 / 17203** | **24576 / 0** |
| wrong results / dependency violations / double-accepted ACKs | 0 / 0 / 0 (but `all_verified=false`) | 0 / 0 / 0 (`all_verified=true`) |
| errors | `enqueue:OperationalError=5`, `claim:OperationalError=10208`, `done:OperationalError=4` | `{}` |
| run wall (s) | 60.05535006523132 | 62.04875564575195 |
| throughput (tasks/s) | 0.0 | 397.2641912738822 |
| claim-hit p99 (ms) | 13495.815643280172 (`n=3`) | 51.8345154456482 (`n=24576`) |
| ready-wait p95 / p99 (ms) | 54148.406982421875 / 54148.406982421875 (`n=3`) | 4911.592483520508 / 13964.025020599365 (`n=24576`) |
| shard + producer CPU (s) | 669.154994 + 1.759182 = 670.914176 | 446.73209399999996 + 5.803013 = 452.53510699999996 |
| exported `cpu_per_verified_task_ms` | 670914.176 — **invalid fallback, see below** | 18.413700642903645 (standalone only) |
| sampled RSS peak (MiB) | 432 | 459 |
| maximum threads / shard | 258 | 5 |
| maximum simultaneous claimed | 3 | 1023 |
| producer lag max (s) | 0 | 24.820963621139526 |
| lock calls / total wait (s) / max (s) | 10380 / 103047.437 / 10.1009 | 67442 / 531.864 / 0.1501 |
| shard CPU p50 (cores) / `host_cpu_limited` | 11.07 / true | 8.32 / true |

The baseline's exact `protocol_issues` are:

```text
final_status={'pending': 7370, 'claimed': 3}
not all tasks verified
missing_rows=17203
errors={'enqueue:OperationalError': 5, 'claim:OperationalError': 10208, 'done:OperationalError': 4}
claim_hit_p99_ms=13495.815643280172 exceeds lease
```

The candidate's `protocol_issues` is `[]`. Its clean/drained result is a single-cell result, not a new sustained-latency PASS: its ready-wait p95 was approximately 4.912 seconds. The measurements show severe baseline contention and an early stop; they do not by themselves prove a unique root cause.

## Why no ratio or scale verdict is calculated

This pair is **incomplete for comparative analysis** because the baseline is non-clean and has zero verified tasks; independently, the LWA execution/guard failure invalidates equal-LWA comparability for all 20 executed cells. No candidate/baseline CPU, throughput, latency, speedup, median, X2, or X3 ratio is calculated from it. Direct CPU-per-verified-task division is undefined at `verified=0`. The baseline JSON's exported `670914.176 ms/task` is the harness's `max(1, verified)` fallback (`670.914176 s / 1 * 1000`), **not a valid CPU/task measurement** and not a literal successful division; it must not be used in a ratio. The candidate's `18.413700642903645 ms/task` is standalone descriptive data only.

Only one scale seed pair was attempted, and the stop rule withheld the other 18 cells. Therefore there is no three-seed scale median, no N=4096 result, no scale-fault result, no superiority/promotion claim, and no retroactive change to W1j's failed CPU verdict or N3's closed negative/incomplete outcomes. The 18 clean preflight cells do not rescue the failed scale gate. Coord-science's disclosed retry-asymmetry acceptance does not make the failed baseline clean.

## Provenance and immutable hashes

Every executed cell's `formal_guard` records:

```text
source_head=2816290b82903cfd32aa70fa558e8bc636d245c8
source_tree=9a42e2171f8ddb2210fe74b96d6255a4355b830d
harness_head=61c1c88c22ddf7849d65002d84249f714abfae43
harness_tree=c17dae3fa9431a6fd52bce3bcf5b6a26467dc305
baseline_harness_tree=6505a5b9d9a26616c1d6d5c3a805515a254279b3
```

The launch script pins the same heads/trees and uses lambda10, CPUs `0-11`, nice `10`, `ulimit -n 65536`, Python `3.12.16`, and the frozen manifest. Cell JSONs report SQLite `3.54.1`, kernel `5.15.0-177-generic`, and host `lambda10`. Their embedded `provenance.git_head`/`src_tree`/`harness_tree` fields are empty because the execution archive has no `.git`; the exact `formal_guard`, launch script, slot entry, and archive `TREE_HEAD` are used instead of inventing those fields.

Key evidence SHA-256 values:

| evidence | SHA-256 |
|---|---|
| raw `SHA256SUMS` (787 entries) | `83f99298b9e4727ba47377c9f50dc0a409aca27aabc8324eb2d3578fd16ca356` |
| `launch.sh` | `044fc9acbc12c131371f91692da0240fee90ae4bf37c8898fcdbd8ef7369bc35` |
| `window.log` | `e66b3c90af5113a0e9153ccbdddc60349c0b51d6c127d55631776ba665ad4c93` |
| `slot_entry.txt` | `15cff3f7118133c79b320475d3e93019ef535bcb9287b621e5705b055432f0a1` |
| failed baseline cell JSON | `0a5c2fc68fb554ae11b7656fa2f2c41343de1091e0dfd3ca59e992f3c72e163c` |
| clean candidate partner JSON | `500f2f647273231c004fd212cfa4c9129a497d78954e69d1a9255a37c3ccbf2d` |

Frozen documents remain byte-identical: manifest `94f18132184ae42666917e5b58deb7805d16921b0a3af1478b844a9c018898c1`, protocol `ee1a5bdbb9be17df895f162ed40d76873b3a1755aa7140d950f199f18555d04b`, split `ab13db00b735bedbdc91b97ab55ec5f9e0a1f92f4dbc3006fe74d42218351284`, and freeze record `1997ad2b1c1a3d8492f7dd860e5e66fcc00d5ab7a43a30ec63752408394897a5`. A4/A5/W1f/W1j/N3A/N3B history remains preserved; this PR adds only this outcome document.

## All 20 executed cell records

`status / clean` is the raw cell status followed by `protocol_clean`. Full per-file hashes for these and every work file are in the raw `SHA256SUMS`.

| # | cell ID | status / clean | verified | end reason | cell JSON SHA-256 |
|---:|---|---|---:|---|---|
| 1 | `mansio-n64-h0-uniform-k8-nofault-s20270500-C90.0` | ok / true | 768 | drained | `0653b4c68ed88da82cf5240985fe7e3eb46a2d82d5ffe39afa67fae267e26f6f` |
| 2 | `mansio_readiness-n64-h0-uniform-k8-nofault-s20270500-C90.0-db2-w2-r1-i128-lwa1` | ok / true | 768 | drained | `4650a4e87ea3af21ff6d189b570df0e46d27c2878c6c40594aaf402b8ecda565` |
| 3 | `mansio-n64-h0-uniform-k8-nofault-s20270501-C90.0` | ok / true | 768 | drained | `a591bf950c6e1a54451100a26819087f393607f6f415808a83d53169cc3e5035` |
| 4 | `mansio_readiness-n64-h0-uniform-k8-nofault-s20270501-C90.0-db2-w2-r1-i128-lwa1` | ok / true | 768 | drained | `2c372aba702cf1d9981fa7db65d4246976ed24e051d07aac4f3eff28c03e63bc` |
| 5 | `mansio-n64-h0-uniform-k8-nofault-s20270502-C90.0` | ok / true | 768 | drained | `23fd89a30d203efbef8c109833ca4126636fd46b781725dd1ab2a7487141ce02` |
| 6 | `mansio_readiness-n64-h0-uniform-k8-nofault-s20270502-C90.0-db2-w2-r1-i128-lwa1` | ok / true | 768 | drained | `2774bfb3ce492613389f458ef933d50e758a3348ebb62fe74365a3c3b2e0be34` |
| 7 | `mansio-n64-h0-uniform-k8-crash-s20270500-C120.0` | ok / true | 768 | drained | `baf24472652882a727f90cd4b7b137b6414e76c5ffc9f4027005f7b1037d918f` |
| 8 | `mansio_readiness-n64-h0-uniform-k8-crash-s20270500-C120.0-db2-w2-r1-i128-lwa1` | ok / true | 768 | drained | `0b47124ce4573bdbee8256b58069c215b62f7f8547074d508d5adab8851f8fa2` |
| 9 | `mansio-n64-h0-uniform-k8-crash-s20270501-C120.0` | ok / true | 768 | drained | `491cf83e79d3f763533a0411b0834af310550899e8798f4ec60c712ac1fbe032` |
| 10 | `mansio_readiness-n64-h0-uniform-k8-crash-s20270501-C120.0-db2-w2-r1-i128-lwa1` | ok / true | 768 | drained | `07426829b51ee0050a93554e665bfac086140fdd057551874118254150704a7a` |
| 11 | `mansio-n64-h0-uniform-k8-crash-s20270502-C120.0` | ok / true | 768 | drained | `f2fe79a3e0ad3b18484e58caf955a8484e8266d90ecb2132bb4f4061df7c56a7` |
| 12 | `mansio_readiness-n64-h0-uniform-k8-crash-s20270502-C120.0-db2-w2-r1-i128-lwa1` | ok / true | 768 | drained | `5404cafe2ec2469e55ce50071056f7f030870a9d9657bf5f6bd3e74c1dca665b` |
| 13 | `mansio-n64-h0-uniform-k8-pause-s20270500-C120.0` | ok / true | 768 | drained | `4d4e3e17b988598018eb988ebf6676c7eca5ad3a2dce470e08dbb088dcf058c1` |
| 14 | `mansio_readiness-n64-h0-uniform-k8-pause-s20270500-C120.0-db2-w2-r1-i128-lwa1` | ok / true | 768 | drained | `981ae96e865075faf7c0c0fcc15fccff7535f64725ddb6ae4d9998f0bfd02023` |
| 15 | `mansio-n64-h0-uniform-k8-pause-s20270501-C120.0` | ok / true | 768 | drained | `3022909a777f7e28dca4d97de636d32a90a4fe0af5b071a6a3c780d2572c4d82` |
| 16 | `mansio_readiness-n64-h0-uniform-k8-pause-s20270501-C120.0-db2-w2-r1-i128-lwa1` | ok / true | 768 | drained | `ebc010af17c6e61973c2c73f03d43d605adb0878a7d09fdd3a6790a4118fdddd` |
| 17 | `mansio-n64-h0-uniform-k8-pause-s20270502-C120.0` | ok / true | 768 | drained | `0edff82351b30e601e1892c7158708111ae3c3b5a2265475cfa72be07f4e210e` |
| 18 | `mansio_readiness-n64-h0-uniform-k8-pause-s20270502-C120.0-db2-w2-r1-i128-lwa1` | ok / true | 768 | drained | `b0fa7a373a48b56484be2b45117a9ae40d959330b5cc9eb53d7a9849296dbc0c` |
| 19 | `mansio-n2048-h0-uniform-k8-nofault-s20270503-C300.0` | ok / false | 0 | infeasible_early | `0a5c2fc68fb554ae11b7656fa2f2c41343de1091e0dfd3ca59e992f3c72e163c` |
| 20 | `mansio_readiness-n2048-h0-uniform-k8-nofault-s20270503-C300.0-db2-w2-r1-i128-lwa1` | ok / true | 24576 | drained | `500f2f647273231c004fd212cfa4c9129a497d78954e69d1a9255a37c3ccbf2d` |

The local evidence directory is read-only. Its original raw `SHA256SUMS` was not edited to add the derivative `OUTCOME.md`; the original 787-file verification therefore remains a verification of the untouched raw payload, while this outcome document's separate hash is reported in the PR.
