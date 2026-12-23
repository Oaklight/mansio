#!/bin/bash
# One-shot C0b2 queue (lambda10): recovery gate, then arms S,P4,H4,H4x into a NEW dir. No secrets in this file.
# Usage: queue_c0b2.sh <frozen_git_sha>. Key arrives once on a mode-600 FIFO (ssh -T stdin); env-only.
B=/var/tmp/pding/mansio-v1-scale
T=$B/c0b2; OUT=$B/c0b2-results; LOG=$B/c0b2-queue.log
PY=/homes/pding/ml_lab/envs/pyco/bin/python3.12
PRELOAD=0.10056   # ledger-charged total of C0 + invalid C0b (estimate basis), counted in the cumulative $1 cap
log() { echo "$(date -u +%FT%TZ) $*" >> $LOG; }
exec 9>$B/c0b2.lock; flock -n 9 || { echo "duplicate queue refused"; exit 3; }
[ -e $B/c0b2.started ] && { log "REFUSED already started"; exit 4; }
[ -e $OUT/recovery.json ] && { log "REFUSED c0b2 results exist"; exit 4; }
pgrep -f "run_arm_c|recovery_check" >/dev/null && { log "REFUSED another stage_c process is running"; exit 4; }
[ "$(git -C $T rev-parse HEAD)" = "$1" ] && [ -z "$(git -C $T status --porcelain)" ] || { log "REFUSED tree != frozen sha $1 or dirty"; exit 6; }
[ "$(git -C $T rev-parse HEAD:src/mansio_v1)" = "9441b1671ab5555b59fdea2f5a25d08f8d583476" ] || { log "REFUSED src tree != A6 source"; exit 6; }
mkdir -p $OUT
FIFO=/dev/shm/pding-c0b2-key.fifo; rm -f $FIFO; mkfifo -m 600 $FIFO
log "queued frozen=$1 waiting for key"
exec 8<>$FIFO   # read-write open: does not block without a writer, so the timeout below is reachable
IFS= read -r -t 900 K <&8 || { log "KEY_NOT_RECEIVED, aborting (nothing ran)"; rm -f $FIFO; exit 5; }
exec 8<&-; rm -f $FIFO; export MANSIO_ROSETTA_API_KEY="$K"; unset K
touch $B/c0b2.started
export ROSETTA_CONNECT_TO=127.0.0.1:18443 PYTHONPATH=src:. MANSIO_C0B_OWNER_APPROVAL=1
ulimit -n $(ulimit -Hn); cd $T
L=$OUT/ledger-c0b2.jsonl
log "recovery gate load=$(cut -d' ' -f1-3 /proc/loadavg)"
taskset -c 0-11 nice -n 10 $PY -m research.v1_scale.stage_c.recovery_check --out $OUT --ledger $L \
  --price-file $B/c0-estimates.json --preload-usd $PRELOAD >> $LOG 2>&1
rc=$?
log "recovery rc=$rc"
[ $rc -eq 0 ] || { log "HALT: recovery gate failed; no arm ran"; log C0B2_DONE; exit 9; }
for arm in S P4 H4 H4x; do
  log "start arm $arm load=$(cut -d' ' -f1-3 /proc/loadavg)"
  taskset -c 0-11 nice -n 10 $PY -m research.v1_scale.stage_c.run_arm_c --arm $arm --out $OUT \
    --ledger $L --price-file $B/c0-estimates.json --estimated-rates --preload-usd $PRELOAD \
    --jobs 3 --cap 1.0 >> $LOG 2>&1
  r=$($PY -c "import json;print(json.load(open('$OUT/$arm.json'))['end_reason'])" 2>/dev/null)
  v=$($PY -c "import json;d=json.load(open('$OUT/$arm.json'));print(d.get('verified'))" 2>/dev/null)
  log "arm $arm end_reason=$r verified=$v"
  [ "$r" = all_done ] && [ "$v" != 0 ] && [ "$v" != None ] || { log "HALT after $arm"; break; }
done
log C0B2_DONE
