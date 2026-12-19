# Independent v0 auth bottleneck diagnosis (MIGRATION gate 3)

Status: **已完成** (diagnosis, bounded harness, reference fix helpers, regression
tests, evidence); **已验证** (harness smoke/full run, 9 regression tests, v0
worktree left clean). **未验证** (end-to-end production deployment, multi-host
or multi-process load, sustained >32-request concurrency).

Scope: isolate token lookup, authorization, server/route handling, DB access,
and HTTP transport cost for the v0 notification benchmark. v0 production code
was **not modified**. The harness imports v0 read-only from
`/home/pding/projects/mansio-wt-notification-benchmark-20261218`
(HEAD `e475787`; clean before and after the run), uses temporary SQLite
databases, and bounds every load phase (20 sequential + 32 requests at
concurrency 8 per case, 15 s client timeout).

## Answer

The scaling collapse is the **per-request O(N) token lookup** in
`TokenStore.validate_detailed`, amplified by the server's threaded auth path:

1. Every authenticated request executes a full `tokens` table scan joined to
   `accounts`, materializes every row as `sqlite3.Row`, and runs
   `secrets.compare_digest` per row in Python. SQLite VM steps for that SELECT
   grow linearly: **48 / 1830 / 18030** for 1 / 100 / 1000 tokens. Direct p50
   lookup time follows: **0.0069 / 0.1283 / 1.2394 ms**; the full production
   `validate_detailed` (scan + compare + `last_used_at` update commit):
   **0.0275 / 0.1646 / 1.4809 ms**.
2. The auth middleware calls this through `asyncio.to_thread` (one hop for
   `has_tokens`, another for `validate_detailed`). At 8 concurrent requests
   with 1000 tokens, worker threads hold the GIL while building 1000-row
   results and comparing hashes, so requests queue: **8.0 rps, p50 1008.6 ms,
   server CPU 255%** for production auth.
3. The rest of the stack is not the bottleneck. At 1000 tokens in the same
   run, `GET /health` (transport/server only) did **345.4 rps, p50 19.5 ms**;
   empty `GET /v1/query` with no auth (`none`: server + route + query DB)
   did **159.5 rps, p50 44.0 ms**; benchmark-only in-memory auth (`fast`) did
   **120.8 rps, p50 59.6 ms**; the reference fix (`fixed`) did **112.6 rps,
   p50 67.0 ms**; production auth (`real`) fell to **8.0 rps, p50 1008.6 ms**.
   Production auth is ~15x slower in p50 and ~14x lower in throughput than the
   same server with indexed lookup.

Two secondary findings correct the earlier benchmark interpretation:

- **`has_tokens` COUNT(*) is not a scaling cost.** SQLite 3.53 answers
  `SELECT COUNT(*) FROM tokens` with `OP_Count` in **9 VM steps** at 1, 100, and
  1000 rows (p50 0.0039-0.0047 ms). `EXISTS` is also constant (15 steps,
  0.0034-0.0036 ms). Replacing it is tidy but does not explain the collapse.
- **`last_used_at` write commit is a separate write amplification cost, not the
  primary cause in this bounded run.** `UPDATE tokens SET last_used_at ...` +
  commit measured p50 **0.0058 ms** on the temporary WAL database. It doubles
  the auth path into two worker hops and writes on every validated request;
  throttling is still recommended to remove per-request writes and multi-writer
  contention, but the O(N) scan is the dominant term (1.24 ms lookup vs
  0.006 ms update at N=1000).

## Evidence

Full JSON: [`results/auth_profile.json`](results/auth_profile.json). Host was
shared and noisy; absolute numbers drift with background load, so compare
profiles within the same token count and use the deterministic VM step counts
as the structural evidence.

### Direct TokenStore components (p50 ms, temp v0-seeded DB)

| tokens | scan SELECT VM steps | indexed lookup VM steps | hash SHA-256 | full-scan lookup | indexed lookup | update last_used+commit | `validate_detailed` total |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 48 | 33 | 0.0008 | 0.0069 | 0.0095 | 0.0058 | 0.0275 |
| 100 | 1830 | 33 | 0.0009 | 0.1283 | 0.0098 | 0.0061 | 0.1646 |
| 1000 | 18030 | 33 | 0.0009 | 1.2394 | 0.0096 | 0.0058 | 1.4809 |

`EXPLAIN QUERY PLAN` for the proposed lookup:
`SEARCH t USING INDEX sqlite_autoindex_tokens_2 (token_hash=?)` and
`SEARCH a USING INDEX sqlite_autoindex_accounts_1 (account_id=?) LEFT-JOIN`.
The UNIQUE `token_hash` index already exists; no schema migration is needed.

### HTTP separation (empty `GET /v1/query`, 20 seq + 32 at concurrency 8)

| tokens | profile / endpoint | seq rps | seq p50 ms | conc rps | conc p50 ms | conc p95 ms | server CPU % |
|---:|---|---:|---:|---:|---:|---:|---:|
| 1 | `none` `/health` | 1227.4 | 0.790 | 2011.0 | 3.323 | 6.354 | 84.6 |
| 1 | `none` `/v1/query` | 683.1 | 1.494 | 833.4 | 8.102 | 17.925 | 74.3 |
| 1 | `fast` `/v1/query` | 332.6 | 3.075 | 450.4 | 16.866 | 25.206 | 96.6 |
| 1 | `fixed` `/v1/query` | 260.9 | 3.444 | 286.5 | 26.760 | 38.883 | 101.4 |
| 1 | `real` `/v1/query` | 178.9 | 5.383 | 199.6 | 36.581 | 56.899 | 107.7 |
| 100 | `none` `/health` | 246.1 | 3.537 | 430.9 | 15.947 | 32.119 | 70.4 |
| 100 | `none` `/v1/query` | 150.3 | 5.848 | 190.8 | 38.021 | 64.320 | 87.7 |
| 100 | `fast` `/v1/query` | 86.8 | 10.991 | 110.3 | 67.008 | 104.038 | 92.0 |
| 100 | `fixed` `/v1/query` | 81.8 | 12.127 | 101.9 | 74.264 | 113.305 | 102.4 |
| 100 | `real` `/v1/query` | 71.3 | 13.883 | 47.0 | 180.223 | 234.739 | 159.8 |
| 1000 | `none` `/health` | 145.9 | 6.586 | 345.4 | 19.503 | 35.925 | 64.2 |
| 1000 | `none` `/v1/query` | 113.9 | 8.778 | 159.5 | 43.959 | 75.429 | 87.6 |
| 1000 | `fast` `/v1/query` | 83.9 | 11.873 | 120.8 | 59.572 | 88.654 | 87.9 |
| 1000 | `fixed` `/v1/query` | 102.8 | 9.098 | 112.6 | 66.952 | 98.913 | 103.9 |
| 1000 | `real` `/v1/query` | 53.4 | 17.498 | 8.0 | 1008.587 | 1117.837 | 255.5 |

Profiles:

- `none`: `allow_unauthenticated=True`, no `TokenStore` — isolates HTTP server,
  route, and empty query DB.
- `fast`: benchmark-only in-memory validation cache — isolates auth from DB scan.
- `fixed`: reference indexed lookup + throttled `last_used_at` + `EXISTS`
  `has_tokens` on the real `TokenStore` connection — demonstrates the fixes.
- `real`: unmodified production `TokenStore`.

At 1 token production auth adds ~1.9 ms p50 over `none`; at 100 tokens it adds
~142 ms concurrent p50; at 1000 tokens it adds ~965 ms concurrent p50 and drives
CPU to 2.55 cores while throughput drops below the query/transport floor.

### Reproduce

```bash
PYTHON=/data/pding/miniforge3/envs/mansio/bin/python
V0=/home/pding/projects/mansio-wt-notification-benchmark-20261218
MANSIO_V0_ROOT="$V0" "$PYTHON" research/auth-diagnosis/microbench.py \
  --tokens 1,100,1000 --seq 20 --concurrency 8 --total 32 \
  --results-dir research/auth-diagnosis/results
MANSIO_V0_ROOT="$V0" "$PYTHON" -m pytest research/auth-diagnosis/tests/test_auth_diagnosis.py -q
```

## Root cause in code

- `packages/mansio/src/mansio/token_store.py::TokenStore.validate_detailed`:
  prefix check, SHA-256, then `SELECT ... FROM tokens t LEFT JOIN accounts a`
  with **no WHERE clause**, `fetchall()`, Python loop with
  `secrets.compare_digest` per row, then `UPDATE tokens SET last_used_at` +
  `commit()` per request.
- `packages/mansio/src/mansio/adapters/http.py::_authenticate_request`:
  `await asyncio.to_thread(token_store.has_tokens)` followed by
  `await asyncio.to_thread(token_store.validate_detailed, ...)`, so every
  authenticated request enqueues two worker calls; the default executor is
  bounded (about 26 threads here) and each worker competes for the GIL while
  materializing N rows.
- `TokenStore._conn()` uses thread-local SQLite connections in WAL mode; the
  scan is CPU/GIL-bound per request, and the per-request write adds a commit.

## Fixes

These are documented and measured as a benchmark-only reference in
[`reference_fix.py`](reference_fix.py) / [`server.py`](server.py). They are not
applied to v0 production by instruction; apply them in a separate reviewed v0
PR or implement the equivalent in v1.

1. **Indexed lookup by token hash.** Query
   `... WHERE t.token_hash = ? LIMIT 1` using the existing UNIQUE index, then
   keep one `secrets.compare_digest(provided_hash, stored_hash)` check and the
   existing disabled/supertoken/`COALESCE(account_id, user_id)` semantics.
   Measured `fixed` profile at 1000 tokens: 112.6 conc rps / p50 67.0 ms
   (vs 8.0 rps / 1008.6 ms real), and direct lookup 0.0096 ms (vs 1.2394 ms
   scan). No schema change, no data migration.
2. **Throttle `last_used_at` writes.** Allow at most one write per token id per
   interval (reference default 60 s, bounded map, thread-safe). Trade-off:
   `last_used_at` can lag by the interval and resets on restart; it is
   metadata only. Multi-process servers write at most once per interval per
   process. If strict freshness is required, use a batched background writer
   instead.
3. **`EXISTS` for `has_tokens`.** `SELECT EXISTS(SELECT 1 FROM tokens)` is
   clearer than `COUNT(*)` and remains constant; optional combined with (1)
   to avoid two worker hops per request.
4. **Single auth worker call.** Once lookup is indexed (~10 µs), combine
   prefix/hash/lookup/state into one `to_thread` (or inline if the SQLite read
   is proven non-blocking for the deployment), removing the extra executor hop.
5. **v1 design rule.** Keep credential lookup indexed by hash or primary token
   id (`validate_token_id` for open streams is already O(1) by primary key);
   never scan all credentials per request; keep `last_used_at`/presence as
   throttled or asynchronous metadata, not on the request critical path.

## Regression tests

`tests/test_auth_diagnosis.py` (9 tests, `已验证`, run with the command above):

- Indexed lookup semantics matrix: user, supertoken, disabled account, NULL
  `account_id` fallback, legacy `pzt-`, invalid/unknown tokens; lookup does not
  write `last_used_at`.
- Rotation invalidates old token and accepts new; account re-enable/disable
  state is honored; supertokens ignore account state.
- Deterministic SQLite VM-step guard: full scan grows >10x from 1 to 1000
  tokens; indexed lookup stays constant (33 steps) and < scan/10; `EXISTS` and
  `COUNT(*)` stay constant; `EXPLAIN QUERY PLAN` asserts index use on
  `token_hash=?`.
- `has_tokens` emptiness parity; `last_used_at` write helper updates row.
- `LastUsedThrottle`: interval gating, per-token isolation, `forget`, bounded
  map eviction, thread-safety (single winner across 64 concurrent calls),
  invalid arguments.
- Optional v0 parity test (runs because the v0 checkout is present): compares
  `kind/token_id/user_id/account_id/token_hash` between v0
  `TokenStore.validate_detailed` and `reference_fix.lookup_token` across user,
  supertoken, disabled, legacy, and invalid tokens, plus `has_tokens` on empty
  and populated databases.

## Compatibility and rollback

- **Compatibility:** no schema change; the UNIQUE `token_hash` index is
  existing. Response shape, status codes, and `Principal` construction are
  unchanged. Indexed hash lookup does not leak token prefixes because the
  lookup key is the SHA-256 of a 192-bit random secret; the constant-time
  comparison is retained on the matched row. Throttling changes only the
  freshness of `last_used_at` metadata (bounded by the interval).
- **Rollback:** revert the query to the previous scan and drop the throttle
  (or set interval to 0); no data migration or API change is involved.
- **MIGRATION gate 3:** token lookup/authorization/request-handling costs are
  isolated from polling/SSE and DB-write effects; bounded 1/100/1000-token
  results reproduce the scaling shape (not the absolute timing).

## Limitations

- One host, loopback HTTP, one server process, temporary local SQLite; the host
  was shared and load varied between cases, so absolute latency/throughput are
  indicative and earlier/later runs differ. Ratios within a token count and VM
  steps are the stable evidence.
- Bounded request counts (20 sequential, 32 at concurrency 8) are deliberately
  small; sustained 100/1000-concurrent clients and multi-process contention
  were not re-run here. The existing benchmark's 100-concurrent microbenchmark
  is consistent with this shape.
- `fast` and `fixed` profiles are benchmark-only instrumentation, not product
  code. The 60 s throttle value is a starting point, not tuned for production.
- `last_used_at` commit cost measured on the temporary filesystem is low; on
  slower/network storage or with concurrent writers it can be larger, which is
  why throttling remains part of the fix.
