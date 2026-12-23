#!/bin/bash
# One-shot C0b queue (lambda10). No secrets in this file. Usage: queue_c0b.sh <frozen_git_sha>
# The API key arrives once on a mode-600 FIFO (ssh -T stdin) and lives only in this process' environment.
B=/var/tmp/pding/mansio-v1-scale
T=$B/c0b; OUT=$B/c0b-results; LOG=$B/c0b-queue.log
PY=/homes/pding/ml_lab/envs/pyco/bin/python3.12
log() { echo "$(date -u +%FT%TZ) $*" >> $LOG; }
exec 9>$B/c0b.lock; flock -n 9 || { echo "duplicate queue refused"; exit 3; }
[ -e $B/c0b.started ] && { log "REFUSED already started"; exit 4; }
[ "$(git -C $T rev-parse HEAD)" = "$1" ] && [ -z "$(git -C $T status --porcelain)" ] || { log "REFUSED tree != frozen sha $1 or dirty"; exit 6; }
mkdir -p $OUT
FIFO=/dev/shm/pding-c0b-key.fifo; rm -f $FIFO; mkfifo -m 600 $FIFO
log "queued frozen=$1 waiting for key"
IFS= read -r -t 900 K < $FIFO || { log "KEY_NOT_RECEIVED, aborting (nothing ran)"; rm -f $FIFO; exit 5; }
rm -f $FIFO; export MANSIO_ROSETTA_API_KEY="$K"; unset K
log "key held in process env only; waiting for A6 and the exit probe"
for i in $(seq 1 1680); do   # up to 14 h
  grep -q A6_DONE $B/campaign-a6.log && break
  tmux has-session -t v1scale-A6 2>/dev/null || { log "ABORT: A6 session gone without A6_DONE (abnormal end); nothing ran"; exit 7; }
  sleep 30
done
grep -q A6_DONE $B/campaign-a6.log || { log "ABORT: A6 wait timed out; nothing ran"; exit 7; }
log "A6 finished"
for i in $(seq 1 600); do    # up to 5 h
  grep -q 'probe rc=' /var/tmp/pding/mansio-v1-exit/run.log 2>/dev/null && break
  pgrep -f exit_wait.sh >/dev/null || { log "ABORT: exit_wait.sh not running and no probe rc line; nothing ran"; exit 8; }
  sleep 30
done
grep -q 'probe rc=' /var/tmp/pding/mansio-v1-exit/run.log || { log "ABORT: exit probe wait timed out; nothing ran"; exit 8; }
log "exit probe finished: $(tail -1 /var/tmp/pding/mansio-v1-exit/run.log 2>/dev/null)"
touch $B/c0b.started
export ROSETTA_CONNECT_TO=127.0.0.1:18443 PYTHONPATH=src:. MANSIO_C0B_OWNER_APPROVAL=1
ulimit -n $(ulimit -Hn); cd $T
for arm in S P4 H4 H4x; do
  log "start arm $arm load=$(cut -d' ' -f1-3 /proc/loadavg)"
  taskset -c 0-11 nice -n 10 $PY -m research.v1_scale.stage_c.run_arm_c --arm $arm --out $OUT \
    --ledger $OUT/ledger-c0b.jsonl --price-file $B/c0-estimates.json --estimated-rates --preload-usd 0.072618 \
    --jobs 3 --cap 1.0 >> $LOG 2>&1
  r=$($PY -c "import json;print(json.load(open('$OUT/$arm.json'))['end_reason'])" 2>/dev/null)
  log "arm $arm end_reason=$r"
  [ "$r" = all_done ] || { log "HALT after $arm"; break; }
done
log C0B_DONE
