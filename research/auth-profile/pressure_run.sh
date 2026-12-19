#!/usr/bin/env bash
# Diagnostic: run stall_probe under background buffered-write pressure on the
# same filesystem. Usage: pressure_run.sh <prep:none|fsync> <label>
# Writes <=768 MiB in a loop to a file in ~/.cache and deletes it afterwards.
set -u
PREP=$1; LABEL=$2
HERE=$(cd "$(dirname "$0")" && pwd)
PY=${PYTHON:-/data/pding/miniforge3/envs/mansio/bin/python}
F=$HOME/.cache/stall-pressure.bin
( while true; do dd if=/dev/zero of="$F" bs=1M count=768 status=none conv=notrunc; done ) >/dev/null 2>&1 &
DDPID=$!
trap 'kill $DDPID 2>/dev/null; pkill -f "dd if=/dev/zero of=$F" 2>/dev/null; rm -f "$F"' EXIT
sleep 2
echo "pressure loop pid=$DDPID loadavg=$(cut -d' ' -f1-3 /proc/loadavg)"
$PY "$HERE/stall_probe.py" --mode indexed --prep "$PREP" --label "$LABEL" --out "$HERE/results/stall_$LABEL.json"
echo "probe exit=$? loadavg=$(cut -d' ' -f1-3 /proc/loadavg)"
