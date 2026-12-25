# N2 overlap model research guard

- `guard.py`: opt-in durable SQLite membership, single-flight, dependency/release-edge, and resource guard.
- `probe.py`: offline deterministic membership, forked-process single-flight, and release-edge probes.
- `runner.py`: focused matched controls reusing the existing 6×3 workload and seeds.
- `analyze.py`: matched metrics and N2 verdicts; offline artifacts remain `not_run` for formal hypotheses.
- `PROTOCOL.md`: frozen prospective protocol; no formal lambda10/A7 run has occurred.
- `tests/`: targeted offline correctness tests.

Run targeted tests with the project's Python 3.11+ environment:

```bash
PYTHONPATH=src:. python3 -m pytest -q research/overlap_model/tests
```

The guard is research-only; `src/mansio_v1` is unchanged.  Existing negative
fairness/H3 and CPU/tail results are preserved.
