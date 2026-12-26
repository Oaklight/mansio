# W2C outcome — negative/incomplete scale result with LWA guards passed (2026-12-26)

Status: **post-run negative/incomplete outcome; preserved raw and frozen evidence; no retry, relaunch, retune, seed change, comparative PASS, scale claim, or promotion claim**. The exclusive W2C window ended `rc=1` at `2026-12-26T10:52:33Z`. The prior W2 LWA launch/guard failure was **not repeated**: the W2C wrapper exported and checked LWA=1, and all 20 executed cells passed the LWA guard with valid sidecars. This does not erase W2 history or make the W2C scale result successful.

## Window, frozen identity, and evidence

- Frozen protocol: `docs/research/CORE_MATCHED_RESOURCE_W2C_PROTOCOL_20261226.md`; freeze record: `docs/research/CORE_W2C_FREEZE_PIN_4B552AD9_20261226.md`.
- Execution head / `TREE_HEAD`: `4b552ad9a227fa7c8a99347456123116cfe3c24b` (merged #761). Freeze documentation head: `6bce8fcf3327fa06ffa37719375d4cf1b1f29967` (merged #762). Outcome documentation base: `4bbfd5cc61353675698a7e46993a8a456e82fc5b`.
- Execution-head root tree: `7b0c18eeb36b5871018a59aa108fb8739a6e3bc7`; freeze/overlay documentation content root: `c103f7f258e6f86dab711ec5326e93bb11d08243` (also current main root at outcome drafting).
- Production head: `2816290b82903cfd32aa70fa558e8bc636d245c8`; source tree `9a42e2171f8ddb2210fe74b96d6255a4355b830d`; baseline tree `6505a5b9d9a26616c1d6d5c3a805515a254279b3`; Core tree `5e345ea3449077717f2240f9b921428608718f28`.
- Window tag: `core-readiness-20261226-w2c-matched-resource`; slot start `2026-12-26T10:30:10Z`, end `2026-12-26T10:52:33Z`, `rc=1`.
- Raw root: `/var/tmp/pding/a7/raw/core-readiness-2816290b-5e345ea3-w2c-matched-resource/`.
- Local read-only evidence copy: `/home/pding/tmp/w2c-4b552ad9-evidence/`.
- Base archive: `/var/tmp/pding/a7/trees/core-w2c-4b552ad9`; base root `SHA256SUMS` SHA-256 `ab001c7343c2fa2e67b486734295e0a6700e685371fe9a826db8f6075cbd7bd1`; `TREE_HEAD` SHA-256 `ec7321de589742781f853e6b280e32f9fe7a05a89ff09fc29e7a810a7312b4ff`.
- Final freeze/overlay archive content root: `c103f7f258e6f86dab711ec5326e93bb11d08243`; final archive `SHA256SUMS` SHA-256 `4b5f245448fa34886bc972be876c7ed78f174b9c31b30dc6e76e8e8e255e0486`.
- Base verification report: `/var/tmp/pding/a7/trees/core-w2c-4b552ad9-base-verification.json`, SHA-256 `6545ecd2e90b354fba087bc03c8d5e8d25124f7750fd02dbe693cb9eb04c6584`; overlay report: `/var/tmp/pding/a7/trees/core-w2c-4b552ad9-overlay-verification.json`, SHA-256 `e92e6633e4e3a40c20241881d1609a0071b850f283af2d4c272da9bcca1eebeb`.

The raw root contains 20 cell JSONs, 20 `.lwa_guard.json` sidecars, `work/`, `launch.sh`, `window.log`, `slot_entry.txt`, and `SHA256SUMS`. The original manifest has **807 payload entries**; including the manifest itself there are 808 raw files. The local copy independently verified exact coverage and every one of the 807 hashes, with no missing or extra payload paths. Original raw `SHA256SUMS` SHA-256 is `16069b5a8de8a4d9ef4eb2c6183d2207c067dfe1003d55db89694920b8c113a3`, identical locally and remotely. The additional local `OUTCOME.md` is a derivative analysis artifact and is **not** covered by that original raw manifest; its separate hash is reported with the outcome PR.

Frozen documents remain byte-identical: manifest `1015041121c4b91baf70665d0de03100bef6d10416db159fa115548fa45c3658`, protocol `a2926ce6b9f11f8a3286ef07f12fef3ba79cacc11a84651397eb41778ef7d215`, split `6d84dcb28b67dae22ae5dd1c2ccddb2fb71be2b0e647247222740bd2c5818d56`, and freeze record `fa778899d98f7355a8598d30c24644cb06b628a429e28561349ca2ac5dc903b3`. The freeze overlay was limited to the manifest, protocol, and freeze record; executable trees were verified byte-identical. This outcome PR adds only the new outcome document and does not edit those frozen files, the archive, N3/history, or raw evidence.

## LWA wrapper and guard result

The preserved `launch.sh` visibly contains `export MANSIO_V1_LOCAL_WRITE_ADMISSION=1` followed by an exact-`1` fail guard before `exec`, and exports the frozen window/source/harness heads and Core tree. Its SHA-256 is `796ef3a25f5b717f4d83c5c4b6482a769216bbc1db3e539cbb6ee6dc9713b203`.

All **20/20 published cell JSONs** record `cell.local_write_admission=true`. All **20/20 sidecars** were independently checked and have:

- `check_identity = paired_blocks.post_cell_lwa_v1`;
- `asserted_local_write_admission = true` (JSON boolean);
- matching `cell_id` and published filename;
- `published_sha256` exactly equal to the corresponding raw cell JSON's SHA-256.

The sidecars are the dedicated persistent guard records; the in-memory `lwa_guard` field is not expected to appear in the untouched published JSON. Thus the prior W2 omission (baseline false/candidate true with no wrapper export) was not repeated. This is an LWA guard pass only, not a scale or comparative PASS.

## Execution and stop

- Planned: 38 cells in 19 adjacent pairs. Executed: **20 cells**; not executed: **18 cells**.
- All **18/18 N=64 preflight cells** were clean: nine baseline/candidate pairs covering normal, crash, and pause faults with fresh seeds `20270700–20270702`; every cell verified `768/768` with no protocol issues and a valid LWA sidecar.
- The next pair was N=2048, seed `20270703`, normal arrival. The legacy `mansio` baseline returned `status=ok` but `protocol_clean=false`, `end_reason=cap`, after `300.0479693412781 s` against `cap_s=300.0`. Its LWA guard passed.
- Under `paired_blocks`, the candidate partner was attempted once after the baseline's ordinary non-clean `status=ok` result and after its LWA guard passed. `mansio_readiness` returned `status=ok`, `protocol_clean=true`, `end_reason=drained`, and verified `24576/24576`, also with LWA=true and a valid sidecar.
- The runner then stopped before the next pair and exited `rc=1`. Thus 19 of the 20 executed cells were clean and one was non-clean. No N=2048 seeds `20270704`/`20270705`, no N=4096 cells, and no scale crash/pause cells ran.

## Exact N=2048 pair measurements

Values are read from the preserved JSON. Latency histograms retain their bucket-edge meaning. The baseline has a **positive denominator** (`verified=23694`), unlike W2's zero-verified baseline, but the pair remains incomplete and non-clean; that positive denominator does not make a comparative ratio valid.

| metric | legacy `mansio` baseline | `mansio_readiness` candidate partner |
|---|---:|---:|
| cell status / protocol clean | `ok` / **false** | `ok` / **true** |
| LWA in published cell / sidecar | true / valid | true / valid |
| end reason | `cap` | `drained` |
| final DB status | `acked=23694`, `dead=526`, `pending=356` | `acked=24576` |
| verified / missing rows | **23694 / 0** | **24576 / 0** |
| wrong results / dependency violations / double-accepted ACKs | 0 / 0 / 0 (`all_verified=false`) | 0 / 0 / 0 (`all_verified=true`) |
| multi-claim tasks / reclaims / stale ACKs rejected | 816 / 1438 / 1896 | 0 / 0 / 0 |
| errors | `claim:OperationalError=2905`, `done:OperationalError=422` | `{}` |
| run wall (s) | 300.0479693412781 | 63.09184765815735 |
| wall to last ACK (s) | 174.41068959236145 | 62.97702598571777 |
| throughput / peak-5s (tasks/s) | 135.85176490832308 / 653.2 | 390.2375448083792 / 516.0 |
| claim-hit p99 (ms) | 10070.785423185112 | 54.42624121793062 |
| ready-wait p95 / p99 (ms) | 4955.05952835083 / 9195.645570755005 (`n=24220`) | 4788.208723068237 / 14306.645393371582 (`n=24576`) |
| shard + producer CPU (s) | 2980.1589639999997 + 6.335915 = 2986.4948789999997 | 453.416772 + 6.0995349999999995 = 459.5163069999999 |
| exported `cpu_per_verified_task_ms` | 126.04435211445934 — **not valid for comparison** | 18.697766398111977 — standalone only |
| sampled RSS peak (MiB) | 1502 | 460 |
| maximum threads / shard | 243 | 5 |
| maximum simultaneous claimed | 1559 | 1021 |
| total polls | 9372903 | 41381 |
| producer lag max (s) | 33.28498411178589 | 28.540180444717407 |
| lock calls / total wait (s) / max (s) | 110883 / 167328.765 / 10.0816 | 67820 / 564.961 / 0.1291 |
| shard CPU p50 (cores) / `host_cpu_limited` | 11.24 / true | 8.16 / true |

The baseline's exact `protocol_issues` are:

```text
final_status={'acked': 23694, 'dead': 526, 'pending': 356}
not all tasks verified
dead=526
errors={'claim:OperationalError': 2905, 'done:OperationalError': 422}
claim_hit_p99_ms=10070.785423185112 exceeds lease
```

The candidate's `protocol_issues` is `[]`. Its clean/drained result is a single-cell result, not a sustained-latency or comparative PASS; its ready-wait p95 was approximately 4.788 seconds and p99 approximately 14.307 seconds. The measurements show cap exhaustion, dead/pending work, lease/timeout errors, and host CPU pressure; they do not by themselves prove a unique root cause.

## Why no ratio or scale verdict is calculated

This pair is **incomplete for comparative analysis** because the baseline is non-clean at cap with 526 dead and 356 pending tasks plus OperationalErrors and claim-hit p99 above the lease. Although its denominator is positive (`23694`), no candidate/baseline CPU, throughput, latency, speedup, median, X2, or X3 ratio is calculated from it. The baseline's exported `126.04435211445934 ms/task` and the candidate's `18.697766398111977 ms/task` are retained as raw standalone fields, but a naive CPU/task comparison from this failed pair is **invalid for acceptance or superiority claims**. There is no division-by-zero issue in this W2C baseline; the problem is non-clean, incomplete evidence, not arithmetic denominator zero.

Only one scale seed pair was attempted, and the stop rule withheld the other 18 cells. Therefore there is no three-seed scale median, no N=4096 result, no scale-fault result, no comparative/scale/promotion claim, and no retroactive change to W1j's failed CPU verdict, W2's LWA guard failure, or N3's closed negative/incomplete outcomes. The 18 clean preflight cells and the clean candidate partner do not rescue the failed scale gate. Coord-science's disclosed retry-asymmetry acceptance and the valid LWA guards do not make the incomplete pair comparative.

## Provenance and key evidence hashes

Every executed cell's `formal_guard` records:

```text
source_head=2816290b82903cfd32aa70fa558e8bc636d245c8
source_tree=9a42e2171f8ddb2210fe74b96d6255a4355b830d
harness_head=4b552ad9a227fa7c8a99347456123116cfe3c24b
harness_tree=5e345ea3449077717f2240f9b921428608718f28
baseline_harness_tree=6505a5b9d9a26616c1d6d5c3a805515a254279b3
```

The launch script pins the same heads/trees and uses lambda10, CPUs `0-11`, nice `10`, `ulimit -n 65536`, and Python `3.12.16`. Cell JSONs report SQLite `3.54.1`, kernel `5.15.0-177-generic`, and host `lambda10`. Their embedded `provenance.git_head`/`src_tree`/`harness_tree` fields are empty because the execution archive has no `.git`; the exact `formal_guard`, launch script, slot entry, and archive `TREE_HEAD` are used instead of inventing those fields.

| evidence | SHA-256 |
|---|---|
| raw `SHA256SUMS` (807 entries) | `16069b5a8de8a4d9ef4eb2c6183d2207c067dfe1003d55db89694920b8c113a3` |
| `launch.sh` | `796ef3a25f5b717f4d83c5c4b6482a769216bbc1db3e539cbb6ee6dc9713b203` |
| `window.log` | `7d9e79201c269525b9d911a333e4ee590d36a008f4084aac701f4d5a6e7bb9ee` |
| `slot_entry.txt` | `8f089588f9ef08d48d839b593c651fdd56fc1741e9f4a8c90cf2920a11d84e50` |
| failed baseline cell JSON | `9bbf763993662f151656571910700ddfb1eadbe19f8e8579027905234a0eebba` |
| clean candidate partner JSON | `0feeacfd55b1648c6dcbddb3db81322fa2ba5a52d344016ecd967b56c74c90e7` |
| failed baseline `.lwa_guard.json` | `652bb95792f80696a003960ef3e58bc9425cf9963fb8c0b60ba801e0d80eb6c4` |
| clean candidate `.lwa_guard.json` | `7c7fa02365076bb8fc7f60df9746056aad9d0ad701064c9ffb0bb2282092fe52` |

## All 20 executed cell records

`status / clean` is the raw cell status followed by `protocol_clean`. Full per-file hashes for these cells, all 20 sidecars, and every work file are in the original raw `SHA256SUMS`.

| # | cell ID | status / clean | verified | end reason | cell JSON SHA-256 |
|---:|---|---|---:|---|---|
| 1 | `mansio-n64-h0-uniform-k8-nofault-s20270700-C90.0` | ok / true | 768 | drained | `3443aaad8fde6037fa9137829b5edaaf07ff8e61d6d113bd547bf97f09a201da` |
| 2 | `mansio_readiness-n64-h0-uniform-k8-nofault-s20270700-C90.0-db2-w2-r1-i128-lwa1` | ok / true | 768 | drained | `918b0e1485c86fdfea7b3b194ed991a184553822d4db785228827000b05099d4` |
| 3 | `mansio-n64-h0-uniform-k8-nofault-s20270701-C90.0` | ok / true | 768 | drained | `681c1290d359fd2b700597f536f9025da5650a285a09d96ede7bbc20651e1631` |
| 4 | `mansio_readiness-n64-h0-uniform-k8-nofault-s20270701-C90.0-db2-w2-r1-i128-lwa1` | ok / true | 768 | drained | `f58a101886494f49391ccf49717efdee5a07a28d98b4c155c33da45c0a234dee` |
| 5 | `mansio-n64-h0-uniform-k8-nofault-s20270702-C90.0` | ok / true | 768 | drained | `75c1fb54e7d6b9eaf787159dd459643de93cd674c8a747f8eb49cf710f52084c` |
| 6 | `mansio_readiness-n64-h0-uniform-k8-nofault-s20270702-C90.0-db2-w2-r1-i128-lwa1` | ok / true | 768 | drained | `22227ee54572d980ccdf6ea219f6b2071441924d31a92f13b579d4b264ef3106` |
| 7 | `mansio-n64-h0-uniform-k8-crash-s20270700-C120.0` | ok / true | 768 | drained | `cec7eb44da39da30182b4186f0989e178545428c199a5171fe9cacf1ea823176` |
| 8 | `mansio_readiness-n64-h0-uniform-k8-crash-s20270700-C120.0-db2-w2-r1-i128-lwa1` | ok / true | 768 | drained | `bd3ba6f81dab99961cd20d007315191f7329ef59ab9a6948617b71108afe2748` |
| 9 | `mansio-n64-h0-uniform-k8-crash-s20270701-C120.0` | ok / true | 768 | drained | `2edb67e432912f01d6b7e9981f35623201afb9aa0ef9308930205c0e8b1e7f00` |
| 10 | `mansio_readiness-n64-h0-uniform-k8-crash-s20270701-C120.0-db2-w2-r1-i128-lwa1` | ok / true | 768 | drained | `593f8a4a39b1f41b96da7315d97cb1dc84b9aee00264fe6f2bfd513621d6d969` |
| 11 | `mansio-n64-h0-uniform-k8-crash-s20270702-C120.0` | ok / true | 768 | drained | `eb905b4bdca05a082b72597d15f00ac91cd5f2cae6405e6f66e0689024041f9a` |
| 12 | `mansio_readiness-n64-h0-uniform-k8-crash-s20270702-C120.0-db2-w2-r1-i128-lwa1` | ok / true | 768 | drained | `fdaee48b262b5fb5d5755a83d37423ad474ffc0f70d4a61ff57f723efb2a0c76` |
| 13 | `mansio-n64-h0-uniform-k8-pause-s20270700-C120.0` | ok / true | 768 | drained | `44ba61bf8a1c88a0aa4bc9a85e2cbdf81a6d187bfed2c290d2ab7e1925652018` |
| 14 | `mansio_readiness-n64-h0-uniform-k8-pause-s20270700-C120.0-db2-w2-r1-i128-lwa1` | ok / true | 768 | drained | `9a56367df29e3c0278d1bd58672d816e7ab1257d02b8b33e8bcf76a0f622b914` |
| 15 | `mansio-n64-h0-uniform-k8-pause-s20270701-C120.0` | ok / true | 768 | drained | `f10a750cb6cca5cc4d4c9267e699f7353f9a19f8d4909fc19d13a9d4c5e048fa` |
| 16 | `mansio_readiness-n64-h0-uniform-k8-pause-s20270701-C120.0-db2-w2-r1-i128-lwa1` | ok / true | 768 | drained | `a39089845e9fc7a5a6e55f1da848a2b1cb6ab0b00eb643691fbc983f3226e318` |
| 17 | `mansio-n64-h0-uniform-k8-pause-s20270702-C120.0` | ok / true | 768 | drained | `e84a1a53eaf6787fb33a7f5818cedf5e2938ac031dfc78ec7e0e3361cd6eb04a` |
| 18 | `mansio_readiness-n64-h0-uniform-k8-pause-s20270702-C120.0-db2-w2-r1-i128-lwa1` | ok / true | 768 | drained | `bee10fdc4cc7fb7255ada78b6241202124a37aea76443e7e3e8be2250cd75a1a` |
| 19 | `mansio-n2048-h0-uniform-k8-nofault-s20270703-C300.0` | ok / false | 23694 | cap | `9bbf763993662f151656571910700ddfb1eadbe19f8e8579027905234a0eebba` |
| 20 | `mansio_readiness-n2048-h0-uniform-k8-nofault-s20270703-C300.0-db2-w2-r1-i128-lwa1` | ok / true | 24576 | drained | `0feeacfd55b1648c6dcbddb3db81322fa2ba5a52d344016ecd967b56c74c90e7` |

The local evidence directory is read-only. Its original raw `SHA256SUMS` was not edited to add the derivative `OUTCOME.md`; the original 807-file verification therefore remains a verification of the untouched raw payload, while this outcome document's separate hash is reported in the PR. No retry, retune, seed replacement, archive modification, new protocol, or launch is authorized by this record.
