#!/usr/bin/env bash
# Operator isolation evidence sampler for a SnugPy P1 live window (read-only; run on lambda10 next to p1_launch.sh).
# Logs, every 30 s: load, A7 launcher process count, and the affinity + current CPU of every process that can execute
# build/oracle/timing work. Amendment-7 follow-up (2026-12-24): the first sampler matched only
# 'p1_launch|run_p1|live_agent|snugpy_build.cli', so T3/T4 timing workers ('research.v1_scale.snugpy.timing_ab') were
# invisible and their core affinity was never directly observed. This version also matches timing_ab and any taskset
# wrapper, so a timing worker on a wrong core WOULD be recorded. Parent launcher bash processes stay unpinned by design.
# Usage: nohup bash isolation_sampler.sh > <log> 2>&1 < /dev/null &   (default window 9000 s; override: SAMPLE_WINDOW_S)
end=$(( $(date +%s) + ${SAMPLE_WINDOW_S:-9000} ))
while [ "$(date +%s)" -lt "$end" ]; do
  ts=$(date -u +%FT%TZ); load=$(cut -d' ' -f1-3 /proc/loadavg)
  a7=$(pgrep -fc '^(/usr/bin/)?bash /var/tmp/pding/a7/' 2>/dev/null || true)
  line="$ts load=$load a7_launcher_procs=${a7:-0}"
  for p in $(pgrep -f 'p1_launch\.sh|run_p1|live_agent\.py|snugpy_build\.cli|timing_ab|taskset' 2>/dev/null || true); do
    aff=$(awk '/Cpus_allowed_list/{print $2}' /proc/$p/status 2>/dev/null)
    cpu=$(ps -o psr= -p "$p" 2>/dev/null | tr -d ' ')
    cm=$(ps -o comm= -p "$p" 2>/dev/null)
    line="$line | $p aff=$aff cpu=$cpu $cm"
  done
  echo "$line"
  sleep 30
done
