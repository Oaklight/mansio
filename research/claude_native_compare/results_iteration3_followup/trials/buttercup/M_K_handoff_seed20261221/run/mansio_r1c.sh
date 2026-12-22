#!/usr/bin/env bash
set -euo pipefail
export PYTHONPATH=/tmp/mansio-it3-code-7ea9689/src:/tmp/mansio-it3-code-7ea9689
exec python3 -m research.claude_native_compare.iteration3.mansio_r1c_cli --db /tmp/mansio-it3-raw/buttercup-followup/M_K_handoff_seed20261221/run/mbox.db --events /tmp/mansio-it3-raw/buttercup-followup/M_K_handoff_seed20261221/run/hybrid_events.jsonl --claims-dir /tmp/mansio-it3-raw/buttercup-followup/M_K_handoff_seed20261221/run/claims "$@"
