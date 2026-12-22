#!/usr/bin/env bash
set -euo pipefail
export PYTHONPATH=/tmp/mansio-it3-code-5314610/src:/tmp/mansio-it3-code-5314610
exec python3 -m research.claude_native_compare.iteration3.mansio_r1c_cli --db /tmp/mansio-it3-preflight-5314610/mansio_probe/run/mbox.db --events /tmp/mansio-it3-preflight-5314610/mansio_probe/run/hybrid_events.jsonl --claims-dir /tmp/mansio-it3-preflight-5314610/mansio_probe/run/claims "$@"
