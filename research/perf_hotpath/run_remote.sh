#!/usr/bin/env bash
# Post-change runs on one host. Usage: run_remote.sh HOST_LABEL OPT_TREE ORIG_TREE OUT_DIR OPT_SHA ORIG_SHA
# OPT_TREE = git archive of the PR head (harness + optimized src);
# ORIG_TREE = git archive of 3bd4c64-equivalent src (only its src/ is used).
set -u
HOST=$1; OPT=$2; ORIG=$3; OUT=$4; OPT_SHA=$5; ORIG_SHA=$6
mkdir -p "$OUT"
export PYTHONDONTWRITEBYTECODE=1
PIN="taskset -c 0 nice -n 19"
SEEDS="20261221 20261222 20261223 20261224 20261225"
cd "$OPT"
i=0
for s in $SEEDS; do
  common="--seeds $s --profiles uniform,stage_skew"
  run_orig() { MANSIO_SOURCE_COMMIT=$ORIG_SHA PYTHONPATH=$ORIG/src:$OPT $PIN python3 -m research.perf_hotpath.rq2_rerun --label orig \
      --out "$OUT/rq2-orig-$HOST-$s.json" $common --protocols mansio,minimal_project,fair_sqlite; }
  run_opt() { MANSIO_SOURCE_COMMIT=$OPT_SHA PYTHONPATH=$OPT/src:$OPT $PIN python3 -m research.perf_hotpath.rq2_rerun --label opt \
      --out "$OUT/rq2-opt-$HOST-$s.json" $common --protocols mansio,minimal_project_tuned,fair_sqlite_tuned,minimal_project,fair_sqlite; }
  if [ $((i % 2)) -eq 0 ]; then run_orig; run_opt; else run_opt; run_orig; fi
  i=$((i+1))
done
PYTHONPATH=$OPT/src:$OPT $PIN python3 research/perf_hotpath/bench.py --label opt --out "$OUT/bench-opt-$HOST.json"
echo ALL-DONE
