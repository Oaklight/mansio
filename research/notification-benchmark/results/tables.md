### Synthetic strategies — auth_profile=fast

| strategy | agents | published | samples | acked | persist→detect idle p50/p95/p99 ms | persist→detect busy p50/p95/p99 ms | safe-point→delivery p50/p95/p99 ms | persist→processed p50/p95/p99 ms | processed→ACK p50/p95/p99 ms | empty polls/s/agent (meas/theory) | srv CPU % | srv peak RSS MiB | client peak RSS MiB |
|---|---:|---:|---:|---:|---|---|---|---|---|---|---:|---:|---:|
| fixed | 1 | 30 | 30 | 30 | 116.6/169.5/176.7 | 96.6/97.4/97.4 | 0.1/1.9/2.1 | 139.1/310.6/310.7 | 3.2/3.4/3.9 | 4.80 / 5.00 | 4.39 | 44.8 | 27.2 |
| adaptive | 1 | 30 | 30 | 30 | 120.8/765.9/769.5 | 95.7/299.2/299.2 | 0.0/1.0/1.1 | 306.1/774.4/777.9 | 3.1/3.6/3.7 | 1.20 / 1.00 | 3.12 | 44.8 | 27.4 |
| longpoll | 1 | 30 | 30 | 30 | 6.8/7.2/7.5 | 7.0/7.3/7.3 | 0.3/2.5/2.5 | 16.8/309.4/309.5 | 2.7/4.2/4.3 | 0.18 / 0.20 | 3.21 | 44.8 | 27.6 |
| sse | 1 | 30 | 30 | 30 | 2.0/2.2/2.2 | 2.0/2.2/2.2 | 0.1/2.4/2.6 | 11.2/309.7/309.8 | 3.5/4.4/4.6 | 0.00 / 0.00 | 2.79 | 44.8 | 27.6 |
| fixed | 100 | 400 | 400 | 400 | 322.1/500.8/531.4 | 348.1/528.0/546.0 | 0.0/0.3/1.0 | 499.0/665.1/687.0 | 138.7/186.9/194.3 | 4.72 / 5.00 | 100.02 | 46.3 | 31.2 |
| adaptive | 100 | 400 | 400 | 400 | 445.7/756.8/1026.9 | 449.8/819.1/872.6 | 0.0/0.6/1.0 | 579.1/879.1/1028.5 | 74.1/174.6/190.9 | 1.11 / 1.00 | 69.41 | 46.0 | 31.5 |
| longpoll | 100 | 400 | 400 | 400 | 259.9/332.0/349.4 | 229.3/369.2/411.0 | 0.2/0.7/1.0 | 452.6/528.9/561.0 | 131.4/189.5/212.5 | 0.18 / 0.20 | 45.06 | 47.3 | 33.9 |
| sse | 100 | 400 | 400 | 400 | 21.4/48.0/58.8 | 2.4/14.6/21.2 | 0.1/0.9/1.1 | 234.2/376.4/389.9 | 52.7/121.3/133.8 | 0.00 / 0.00 | 46.15 | 46.8 | 36.8 |
| fixed | 1000 | 975 | 902 | 902 | 2546.3/3829.1/4297.2 | 3019.1/3953.9/4370.5 | 0.0/0.1/0.2 | 4600.5/5902.7/6332.4 | 1877.9/2167.3/2228.7 | 0.66 / 5.00 | 112.38 | 70.4 | 57.6 |
| adaptive | 1000 | 1310 | 1221 | 1221 | 2524.6/3720.7/4077.7 | 2637.7/3809.9/4177.7 | 0.0/0.1/0.3 | 3982.0/5283.6/5741.0 | 1391.2/1672.3/1796.6 | 0.65 / 1.00 | 112.84 | 65.8 | 63.0 |
| longpoll | 1000 | 2000 | 2000 | 2000 | 600.6/995.2/1172.7 | 820.7/963.9/995.2 | 0.2/0.3/1.0 | 1158.7/1516.3/1675.3 | 405.7/570.9/659.3 | 0.18 / 0.20 | 99.15 | 69.6 | 63.1 |
| sse | 1000 | 2000 | 2000 | 2000 | 33.2/62.6/77.3 | 26.5/52.6/66.5 | 0.1/1.0/1.2 | 293.4/517.7/590.4 | 168.1/294.9/358.2 | 0.00 / 0.00 | 94.11 | 73.7 | 68.1 |

#### Phase detail — auth_profile=fast

| strategy | agents | wait → notify (wire) ms | wait → detect (after cursor commit) ms | detect → safe point ms | safe point → delivery ms | persist → delivery ms | persist → ACK ms |
|---|---:|---|---|---|---|---|---|
| fixed | 1 | 93.6/165.6/172.8 | 97.4/169.5/176.7 | 0.0/200.6/202.3 | 0.1/1.9/2.1 | 130.5/298.6/298.6 | 142.3/314.1/314.3 |
| adaptive | 1 | 117.6/762.2/765.6 | 120.8/765.9/769.5 | 0.0/202.6/202.8 | 0.0/1.0/1.1 | 297.0/765.9/769.5 | 309.3/777.6/781.0 |
| longpoll | 1 | 3.7/3.8/3.8 | 7.0/7.3/7.5 | 0.0/290.1/291.0 | 0.3/2.5/2.5 | 7.3/299.1/299.2 | 19.5/313.5/313.7 |
| sse | 1 | 2.0/2.2/2.2 | 2.0/2.2/2.2 | 0.0/294.9/295.0 | 0.1/2.4/2.6 | 2.2/299.1/299.2 | 14.7/314.1/314.1 |
| fixed | 100 | 208.8/372.8/398.9 | 337.0/504.7/543.0 | 0.0/52.2/204.9 | 0.0/0.3/1.0 | 337.1/504.8/543.0 | 631.3/789.0/826.0 |
| adaptive | 100 | 361.9/787.4/973.8 | 448.9/813.8/988.2 | 0.0/153.4/259.4 | 0.0/0.6/1.0 | 449.0/813.8/988.2 | 683.2/948.6/1078.5 |
| longpoll | 100 | 127.5/188.1/219.7 | 251.7/354.3/391.2 | 0.0/252.1/283.3 | 0.2/0.7/1.0 | 281.7/354.6/391.4 | 577.9/685.5/712.9 |
| sse | 100 | 7.7/38.7/56.7 | 7.7/38.7/56.7 | 0.0/297.0/297.4 | 0.1/0.9/1.1 | 65.7/298.7/299.2 | 312.1/431.3/444.2 |
| fixed | 1000 | 1028.9/1995.4/2215.1 | 2785.8/3884.2/4312.4 | 0.0/0.0/0.0 | 0.0/0.1/0.2 | 2785.8/3884.2/4312.5 | 6521.4/7899.6/8263.0 |
| adaptive | 1000 | 1212.5/2328.2/2547.6 | 2555.0/3748.9/4127.9 | 0.0/0.0/0.0 | 0.0/0.1/0.3 | 2555.0/3748.9/4128.0 | 5387.3/6782.4/7229.0 |
| longpoll | 1000 | 329.5/473.0/587.9 | 739.1/972.6/1115.7 | 0.0/0.0/0.0 | 0.2/0.3/1.0 | 739.3/972.8/1115.9 | 1553.9/2005.6/2172.6 |
| sse | 1000 | 29.5/58.9/76.8 | 29.5/58.9/76.8 | 0.0/269.1/293.8 | 0.1/1.0/1.2 | 61.7/283.8/297.0 | 471.7/792.9/879.8 |

### Synthetic strategies — auth_profile=real

| strategy | agents | published | samples | acked | persist→detect idle p50/p95/p99 ms | persist→detect busy p50/p95/p99 ms | safe-point→delivery p50/p95/p99 ms | persist→processed p50/p95/p99 ms | processed→ACK p50/p95/p99 ms | empty polls/s/agent (meas/theory) | srv CPU % | srv peak RSS MiB | client peak RSS MiB |
|---|---:|---:|---:|---:|---|---|---|---|---|---|---:|---:|---:|
| fixed | 1 | 30 | 30 | 30 | 115.6/172.2/176.5 | 96.8/100.1/100.1 | 0.1/2.1/2.1 | 140.4/311.2/311.8 | 3.3/4.6/4.7 | 4.80 / 5.00 | 4.8 | 44.7 | 27.3 |
| adaptive | 1 | 30 | 30 | 30 | 120.0/767.8/772.1 | 94.3/299.1/299.1 | 0.1/0.8/0.9 | 305.6/776.7/780.9 | 3.3/3.5/3.6 | 1.20 / 1.00 | 3.39 | 44.7 | 27.5 |
| longpoll | 1 | 30 | 30 | 30 | 7.1/7.5/8.1 | 7.1/9.1/9.1 | 0.3/2.5/3.2 | 17.0/309.9/310.5 | 2.9/4.5/4.6 | 0.18 / 0.20 | 3.4 | 44.8 | 27.7 |
| sse | 1 | 30 | 30 | 30 | 2.0/2.2/2.2 | 2.1/2.3/2.3 | 0.1/2.5/2.6 | 11.7/309.2/309.4 | 3.7/4.5/4.6 | 0.00 / 0.00 | 2.95 | 44.7 | 27.7 |
| fixed | 100 | 400 | 400 | 400 | 645.4/900.8/971.6 | 658.2/916.3/983.7 | 0.0/0.0/0.1 | 1024.8/1293.8/1364.0 | 341.6/420.8/443.8 | 2.89 / 5.00 | 132.84 | 47.9 | 31.5 |
| adaptive | 100 | 400 | 400 | 400 | 876.3/1403.0/1551.0 | 808.3/1344.8/1415.2 | 0.0/0.0/0.7 | 1129.0/1609.9/1689.3 | 253.3/331.8/349.1 | 1.14 / 1.00 | 109.08 | 47.6 | 33.3 |
| longpoll | 100 | 400 | 400 | 400 | 507.0/599.6/617.3 | 489.8/594.5/620.6 | 0.2/0.4/0.9 | 774.9/914.7/954.1 | 239.3/341.5/370.5 | 0.18 / 0.20 | 72.13 | 48.5 | 35.9 |
| sse | 100 | 400 | 400 | 400 | 31.2/72.1/108.4 | 14.8/57.5/80.6 | 0.1/1.0/1.1 | 363.7/527.1/551.4 | 188.9/275.7/309.7 | 0.00 / 0.00 | 73.12 | 48.8 | 38.7 |
| fixed | 1000 | 2000 | 0 | 0 | - | - | - | - | - | 0.00 / 5.00 | 89.18 | 77.5 | 51.6 |
| adaptive | 1000 | 2000 | 0 | 0 | - | - | - | - | - | 0.00 / 1.00 | 85.78 | 77.2 | 54.5 |
| longpoll | 1000 | 2000 | 0 | 0 | - | - | - | - | - | 0.00 / 0.20 | 89.54 | 78.5 | 54.5 |
| sse | 1000 | 836 | 810 | 810 | 21.3/172.8/447.6 | 25.8/97.1/405.9 | 0.1/0.1/0.2 | 2225.3/2982.5/3403.2 | 2218.9/2952.7/3315.5 | 0.00 / 0.00 | 155.5 | 89.6 | 62.1 |

#### Phase detail — auth_profile=real

| strategy | agents | wait → notify (wire) ms | wait → detect (after cursor commit) ms | detect → safe point ms | safe point → delivery ms | persist → delivery ms | persist → ACK ms |
|---|---:|---|---|---|---|---|---|
| fixed | 1 | 94.1/168.3/172.8 | 98.5/172.2/176.5 | 0.0/200.4/201.7 | 0.1/2.1/2.1 | 131.5/298.3/298.5 | 143.6/314.8/314.8 |
| adaptive | 1 | 115.9/763.6/768.1 | 120.0/767.8/772.1 | 0.0/202.4/202.9 | 0.1/0.8/0.9 | 296.8/767.9/772.2 | 308.6/780.0/784.2 |
| longpoll | 1 | 3.6/3.7/3.8 | 7.1/8.1/9.1 | 0.0/289.5/290.0 | 0.3/2.5/3.2 | 7.5/298.7/299.2 | 19.9/314.3/315.0 |
| sse | 1 | 2.1/2.3/2.3 | 2.1/2.3/2.3 | 0.0/294.2/294.5 | 0.1/2.5/2.6 | 2.2/298.8/299.0 | 15.4/313.5/313.7 |
| fixed | 100 | 325.2/577.1/626.9 | 650.7/910.5/978.6 | 0.0/0.0/0.0 | 0.0/0.0/0.1 | 650.7/910.5/978.7 | 1337.3/1601.6/1666.9 |
| adaptive | 100 | 628.5/1202.2/1321.5 | 857.4/1377.2/1487.7 | 0.0/0.0/64.5 | 0.0/0.0/0.7 | 857.5/1377.2/1487.8 | 1377.7/1830.6/1886.5 |
| longpoll | 100 | 229.4/319.2/335.9 | 498.2/596.3/620.6 | 0.0/56.8/268.1 | 0.2/0.4/0.9 | 498.4/596.5/620.8 | 974.0/1157.7/1207.0 |
| sse | 100 | 23.4/67.1/97.9 | 23.4/67.1/97.9 | 0.0/294.7/296.5 | 0.1/1.0/1.1 | 134.9/296.8/298.5 | 541.9/742.1/760.3 |
| fixed | 1000 | - | - | - | - | - | - |
| adaptive | 1000 | - | - | - | - | - | - |
| longpoll | 1000 | - | - | - | - | - | - |
| sse | 1000 | 22.5/121.2/438.6 | 22.5/121.2/438.6 | 0.0/0.0/0.0 | 0.1/0.1/0.2 | 22.6/121.2/438.6 | 4482.9/5639.0/6121.6 |

### Auth profile comparison (fast vs real)

| strategy | agents | fast empty/s/agent | real empty/s/agent | fast persist→detect p50 ms | real persist→detect p50 ms | fast srv CPU % | real srv CPU % | fast acked/samples | real acked/samples |
|---|---:|---:|---:|---:|---:|---:|---:|---|---|
| fixed | 1 | 4.80 | 4.80 | 97.4 | 98.5 | 4.39 | 4.8 | 30/30 | 30/30 |
| adaptive | 1 | 1.20 | 1.20 | 120.8 | 120.0 | 3.12 | 3.39 | 30/30 | 30/30 |
| longpoll | 1 | 0.18 | 0.18 | 7.0 | 7.1 | 3.21 | 3.4 | 30/30 | 30/30 |
| sse | 1 | 0.00 | 0.00 | 2.0 | 2.1 | 2.79 | 2.95 | 30/30 | 30/30 |
| fixed | 100 | 4.72 | 2.89 | 337.0 | 650.7 | 100.02 | 132.84 | 400/400 | 400/400 |
| adaptive | 100 | 1.11 | 1.14 | 448.9 | 857.4 | 69.41 | 109.08 | 400/400 | 400/400 |
| longpoll | 100 | 0.18 | 0.18 | 251.7 | 498.2 | 45.06 | 72.13 | 400/400 | 400/400 |
| sse | 100 | 0.00 | 0.00 | 7.7 | 23.4 | 46.15 | 73.12 | 400/400 | 400/400 |
| fixed | 1000 | 0.66 | 0.00 | 2785.8 | - | 112.38 | 89.18 | 902/902 | 0/0 |
| adaptive | 1000 | 0.65 | 0.00 | 2555.0 | - | 112.84 | 85.78 | 1221/1221 | 0/0 |
| longpoll | 1000 | 0.18 | 0.00 | 739.1 | - | 99.15 | 89.54 | 2000/2000 | 0/0 |
| sse | 1000 | 0.00 | 0.00 | 29.5 | 22.5 | 94.11 | 155.5 | 2000/2000 | 810/810 |

### Auth cost microbenchmark (empty GET /v1/query, 100 concurrent)

| tokens | auth profile | seq rps | seq p50 ms | conc rps | conc p50/p95/p99 ms | server CPU % |
|---:|---|---:|---:|---:|---|---:|
| 1 | real | 1095.1 | 0.74 | 1115.5 | 79.8/125.0/135.3 | 133.7 |
| 1 | fast | 1040.3 | 0.76 | 1201.2 | 77.0/113.5/123.8 | 94.55 |
| 100 | real | 948.4 | 0.82 | 432.8 | 217.1/270.3/285.8 | 208.82 |
| 100 | fast | 978.4 | 1.05 | 1325.5 | 70.6/102.4/112.4 | 97.37 |
| 1000 | real | 544.4 | 1.61 | 49.3 | 1574.9/2749.5/2766.6 | 270.48 |
| 1000 | fast | 591.6 | 1.47 | 817.2 | 110.4/175.5/209.4 | 93.97 |

### Runtime adapters

| runtime / mechanism | safe_point_class | persist→detect p50/p95/p99 ms | safe_point→delivery p50/p95/p99 ms | processed/ACK definition | empty polls/s | srv CPU % / peak RSS MiB | reconnect/lost-notification | status / evidence |
|---|---|---|---|---|---|---|---|---|
| claude-code: mansio-agent poll --format claude (SessionStart hook) | S0/S1 | 112.4/112.4/112.4 | 120.9/123.9/123.9 | 5 ms synthetic work -> explicit /v1/queue/ack after wake/enqueue; wake/enqueue is not processed | - | 14.38 / 44.516 | not per-adapter; transport answers in Reconnect table | adapter code exercised; no LLM turn |
| claude-code: mansio-agent watch --format claude --interval 1.0 (Stop asyncRewake) | S1 | 96.3/103.7/103.7 | 105.2/111.8/111.8 | 5 ms synthetic work -> explicit /v1/queue/ack after wake/enqueue; wake/enqueue is not processed | 0.80/0.80/0.80 | 1.36 / 44.516 | not per-adapter; transport answers in Reconnect table | adapter code exercised; watcher wakes by exit 2, no LLM turn |
| codex: mansio-agent poll --format codex (SessionStart hook) | S0/S1 | 94.3/97.4/97.4 | 105.7/107.1/107.1 | 5 ms synthetic work -> explicit /v1/queue/ack after wake/enqueue; wake/enqueue is not processed | - | 11.25 / 44.516 | not per-adapter; transport answers in Reconnect table | adapter code exercised; no LLM turn |
| codex: mansio-agent codex-stop-hook -> codex queue (stub logs enqueue) | S1 | 95.7/96.4/96.4 | 97.3/98.6/98.6 | 5 ms synthetic work -> explicit /v1/queue/ack after wake/enqueue; wake/enqueue is not processed | 0.80/0.80/0.80 | 1.35 / 44.516 | not per-adapter; transport answers in Reconnect table | adapter code exercised; queue stub logs enqueue, not processed turn; audit: verified on interactive TUI only, codex exec S3 |
| opencode: opencode_wake.js on synthetic session.idle -> mansio-agent watch -> session.prompt stub | S0 (plugin idle event; audit: headless serve only, TUI unverified) | 122.2/123.7/123.7 | 109.0/115.0/115.0 | 5 ms synthetic work -> explicit /v1/queue/ack after wake/enqueue; wake/enqueue is not processed | 0.80/0.80/0.80 | 1.17 / 44.516 | not per-adapter; transport answers in Reconnect table | adapter plugin code exercised with synthetic host event; prompt stub logs call, no LLM turn; audit: opencode 1.19.0 V2 does not emit session.idle |

### Reconnect and lost-notification

| strategy / mechanism | trials | published | detected | lost | recovered by pull | lost after fallback | restart→detect p50/p95/p99 ms | warnings |
|---|---:|---:|---:|---:|---:|---:|---|---|
| fixed | 3 | 9 | 9 | 0 | 0 | 0 | 48.4/161.1/161.1 | - |
| adaptive | 3 | 9 | 9 | 0 | 0 | 0 | 54.7/73.1/73.1 | - |
| longpoll | 3 | 9 | 9 | 0 | 0 | 0 | 1.5/2.8/2.8 | - |
| sse / clean reconnect with Last-Event-ID | 3 | 9 | 9 | 0 | 0 | 0 | 0.8/1.1/1.1 | - |
| sse / reconnect without Last-Event-ID + pull fallback | 1 | 3 | 0 | 3 | 3 | 0 | - | - |
| sse / reconnect with >500 missed (replay truncation) | 1 | 505 | 500 | 5 | 505 | 0 | - | truncated |