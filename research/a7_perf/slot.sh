#!/bin/bash
# A7 exclusive lambda10 slot. Usage: slot.sh <tag> -- <command...>
# Serializes A7 formal runs (FIFO-ish via flock) and also takes the gateway-bench disk lock
# (if it exists) so fsync-bound runs never overlap another team's disk-heavy run.
# Lock order is fixed (a7.lock, then disk.lock) to avoid deadlock. Max wait/run bounded by env.
B=/var/tmp/pding/a7; mkdir -p $B
TAG=$1; shift; [ "$1" = "--" ] && shift
LOG=$B/slot.log
log() { echo "$(date -u +%FT%TZ) $TAG $*" >> $LOG; }
exec 8>$B/a7.lock
log "queued"
flock -w ${A7_MAX_WAIT_S:-14400} 8 || { log "WAIT_TIMEOUT"; exit 75; }
DISK=/tmp/pding-gwbench-phase2/disk.lock
if [ -e "$DISK" ]; then
  exec 9>>"$DISK"
  flock -w ${A7_MAX_WAIT_S:-14400} 9 || { log "DISK_WAIT_TIMEOUT"; exit 75; }
fi
log "start load=$(cut -d' ' -f1-3 /proc/loadavg) cmd=$*"
timeout ${A7_MAX_RUN_S:-3600} "$@"; rc=$?
log "end rc=$rc load=$(cut -d' ' -f1-3 /proc/loadavg)"
exit $rc
