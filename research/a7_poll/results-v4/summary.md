| block | n | h | system | seeds | drained | verified | peak5 tps | hit p50 | hit p99 | wait p95 s | cpu ms/task | lock calls | lock max s | lock >5ms | thr/shard | rss MB | jain | viol |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| pause | 128 | fault:pause | mansio_hub | 3 | 3/3 | 100% | 65.0 | 2.5 | 108 | 2.92 | 31.7 | 4428 | 0.12 | 244 | 10 | 322 | 0.94 | 0 |
| hub-n512 | 512 | 0 | mansio_hub | 3 | 3/3 | 100% | 258.2 | 6.1 | 213 | 2.35 | 21.3 | 17358 | 0.15 | 3174 | 10 | 376 | 0.98 | 0 |
| hub-n1024 | 1024 | 0 | mansio_hub | 3 | 3/3 | 100% | 467.2 | 20.5 | 422 | 0.44 | 49.7 | 46893 | 0.44 | 31745 | 10 | 443 | 0.96 | 0 |
