#!/usr/bin/env bash
# Run-scoped operator sampler. P1_SID is the p1_launch.sh session id; P1_RUNID is its exact run directory name.
# Example: P1_RUNID=p1b-cells13 P1_SID=12345 P1_SAMPLER_OUT=logs/isolation-p1b-cells13.jsonl \
#   SAMPLE_WINDOW_S=9000 nohup bash research/v1_scale/snugpy/protocol/isolation_sampler.sh \
#   > logs/isolation-p1b-cells13.console 2>&1 < /dev/null &
# Analyze only after the launcher exits, with the coordinator's covering A7 attestation:
# python3 isolation_sampler.py analyze --run-id p1b-cells13 --sid 12345 \
#   --sampler-log logs/isolation-p1b-cells13.jsonl --a7-attestation logs/a7-p1b-cells13.json \
#   --output logs/isolation-evidence-p1b-cells13.json
set -euo pipefail
: "${P1_RUNID:?set P1_RUNID to the exact p1_launch.sh run id}"
: "${P1_SID:?set P1_SID to the p1_launch.sh session id}"
: "${P1_SAMPLER_OUT:?set P1_SAMPLER_OUT to a new JSONL output path}"
SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
exec "${HARNESS_PY:-python3}" "$SCRIPT_DIR/isolation_sampler.py" \
  --run-id "$P1_RUNID" --sid "$P1_SID" --output "$P1_SAMPLER_OUT" \
  --window-s "${SAMPLE_WINDOW_S:-9000}" --interval-s "${SAMPLE_INTERVAL_S:-30}"
