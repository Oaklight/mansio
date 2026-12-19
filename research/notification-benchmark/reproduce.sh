#!/usr/bin/env bash
# Reproduce the P1 notification benchmark artifacts.
# Usage: PYTHON=/path/to/python ./reproduce.sh [all|fast|real|reconnect|adapters|summarize]
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
PYTHON="${PYTHON:-python3}"
TARGET="${1:-all}"
RESULTS="$DIR/results"
mkdir -p "$RESULTS"

if [[ "$TARGET" == "all" || "$TARGET" == "fast" ]]; then
  "$PYTHON" "$DIR/run_benchmark.py" \
    --auth-profile fast --strategies fixed,adaptive,longpoll,sse \
    --scales 1,100,1000 --round-timeout-s 30 --results-dir "$RESULTS"
fi
if [[ "$TARGET" == "all" || "$TARGET" == "real" ]]; then
  "$PYTHON" "$DIR/run_benchmark.py" \
    --auth-profile real --strategies fixed,adaptive,longpoll,sse \
    --scales 1,100,1000 --round-timeout-s 30 --results-dir "$RESULTS"
fi
if [[ "$TARGET" == "all" || "$TARGET" == "reconnect" ]]; then
  "$PYTHON" "$DIR/reconnect.py" --trials 3 --results-dir "$RESULTS"
fi
if [[ "$TARGET" == "all" || "$TARGET" == "adapters" ]]; then
  "$PYTHON" "$DIR/adapters_bench.py" --trials 3 --armed-trials 2 --results-dir "$RESULTS"
fi
if [[ "$TARGET" == "all" || "$TARGET" == "summarize" ]]; then
  "$PYTHON" "$DIR/summarize.py"
fi
