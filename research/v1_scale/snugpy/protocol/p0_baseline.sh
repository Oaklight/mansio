#!/usr/bin/env bash
# P0 for the SnugPy flagship (protocol section 11): baseline-ref build + measure + oracle timings + noise floor.
# NO agents, NO model calls. Runs ONLY on lambda10, needs MANSIO_STAGE_D_APPROVAL=1. Use `P0_DRY=1` to print the steps
# (a dry run creates nothing). `P0_STEP=freeze` runs only the read-only manifest check of the base (any host).
# One build with 4 jobs on cores 36-47 (nice 19, ionice -c3); timing sessions on cores 12-15 strictly AFTER the build
# (never concurrent with our builds); /dev/shm work tree capped by the quota check and deleted on ANY exit.
set -euo pipefail
# Own session: every descendant (timeout makes its own process group, so groups are not enough) can be found by session id.
if [ -z "${P0_SESSION:-}" ] && [ "${P0_DRY:-0}" != 1 ] && [ -z "${P0_STEP:-}" ]; then exec env P0_SESSION=1 setsid -w bash "$0" "$@"; fi
BASE=${SNUGPY_BASE:-/var/tmp/pding/snugpy-flagship/base/snugpy}
CODE=${SNUGPY_CODE:-/var/tmp/pding/snugpy-flagship/code}
OUT=${P0_OUT:-/var/tmp/pding/snugpy-flagship/p0}
SHM=${P0_SHM:-/dev/shm/snugpy-flagship/p0}
TC=${SNUGPY_TOOLCHAIN:-/homes/pding/ml_lab/envs/snugpy}
PY=${HARNESS_PY:-/homes/pding/ml_lab/envs/pyco/bin/python3.12}
BUILD_CORES=${BUILD_CORES:-36-47}
TIME_CORES=${TIME_CORES:-12-15}
COMMIT=f940dd53d16315c5a055e9252037a7c6627c683c
DRY=${P0_DRY:-0}
export PYTHONDONTWRITEBYTECODE=1
run() { echo "+ $*"; if [ "$DRY" != 1 ]; then "$@" & local rp=$!; wait "$rp"; fi; }  # background+wait: traps fire at once, not after the step
fail() { echo "P0 FAILED: $*" >&2; exit "${2:-4}"; }

freeze_check() {  # read-only; manifest lines are `<sha256>  ./path`, checked from inside the base
  ( cd "$BASE" && sha256sum -c --quiet ../MANIFEST.sha256 ) && echo base-manifest-ok
}
if [ "${P0_STEP:-}" = freeze ]; then freeze_check; exit $?; fi

if [ "$DRY" != 1 ]; then
  [ "$(hostname)" = lambda10 ] || { echo "P0 runs only on lambda10 (host=$(hostname))" >&2; exit 2; }
  [ "${MANSIO_STAGE_D_APPROVAL:-}" = 1 ] || { echo "needs MANSIO_STAGE_D_APPROVAL=1" >&2; exit 2; }
  case "$SHM" in /dev/shm/snugpy-flagship/?*) ;; *) echo "SHM must be /dev/shm/snugpy-flagship/<sub>" >&2; exit 2;; esac
  case "$OUT" in /var/tmp/pding/snugpy-flagship/?*) ;; *) echo "OUT must be /var/tmp/pding/snugpy-flagship/<sub>" >&2; exit 2;; esac
  case "$SHM$OUT" in *..*) echo "no .. in paths" >&2; exit 2;; esac
  [ -x /usr/bin/time ] || { echo "missing /usr/bin/time" >&2; exit 2; }
  for t in gcc clang ld.lld make patchelf python3; do [ -x "$TC/bin/$t" ] || { echo "missing $TC/bin/$t" >&2; exit 2; }; done
  [ ! -w "$BASE/sources" ] || { echo "frozen base is writable ($BASE/sources); refusing" >&2; exit 2; }
  avail=$(df -m --output=avail /dev/shm | tail -1 | tr -d ' '); [ "$avail" -ge 10240 ] || { echo "/dev/shm has only ${avail} MB free (need >= 10240)" >&2; exit 2; }
  for d in "$SHM" "$OUT"; do case "$d" in "$BASE"|"$BASE"/*) echo "refusing to write under the frozen base" >&2; exit 2;; esac; done
  [ -d "$CODE/research/v1_scale/snugpy" ] || { echo "SNUGPY_CODE=$CODE has no research/v1_scale/snugpy (deploy the reviewed code first)" >&2; exit 2; }
fi

kill_session() {  # signal every process of our session except this shell and an optional kept pid
  local sig=$1 keep=${2:-} p; local -a pids
  mapfile -t pids < <(pgrep -s $$ 2>/dev/null || true)
  for p in "${pids[@]}"; do [ "$p" = "$$" ] || [ "$p" = "$keep" ] || kill -"$sig" "$p" 2>/dev/null || true; done
}
cleanup() {  # runs on any exit: stop every descendant, make the tree deletable, remove it
  local rc=$?
  trap - EXIT INT TERM HUP
  if [ "$DRY" != 1 ]; then
    [ -n "${WATCH:-}" ] && kill "$WATCH" 2>/dev/null || true
    kill_session TERM; sleep 2; kill_session KILL; sleep 1
    [ -e "$SHM" ] && { chmod -R u+w "$SHM" 2>/dev/null || true; rm -rf "$SHM"; }
  fi
  exit $rc
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP

export PYTHONPATH="$CODE"
if [ "$DRY" != 1 ]; then mkdir -p "$OUT"; fi
echo "== freeze check (sha256 manifest of the base)"
if [ "$DRY" = 1 ]; then echo "+ (cd '$BASE' && sha256sum -c --quiet ../MANIFEST.sha256)"; else timeout -k 10 900 bash -c "cd '$BASE' && sha256sum -c --quiet ../MANIFEST.sha256 && echo base-manifest-ok" | tee "$OUT/freeze-check.txt"; fi
echo "== isolated copied workspace"
run timeout -k 10 120 "$PY" -c "from research.v1_scale.snugpy.live_backend import quota_ok; import sys; ok, used = quota_ok('/dev/shm/snugpy-flagship', 700); sys.exit(0 if ok else 3)"
run timeout -k 10 600 "$PY" -c "from research.v1_scale.snugpy.live_backend import copy_workspace; copy_workspace('$BASE', '$SHM/ws')"
# Protocol amendment 1 (NON-PRODUCTION): lambda10 has no Debian-12 -dev libs, so static-lean uses external_libs=conda (toolchain env).
run timeout -k 10 60 "$PY" -m research.v1_scale.snugpy.baseline_patch "$SHM/ws" "$SHM/baseline-patch.json"
ENVV=(env -i PATH="$TC/bin:/usr/bin:/bin" LC_ALL=C HOME="$SHM/home" TMPDIR="$SHM/tmp" PYTHONPATH="$SHM/ws" PYTHONDONTWRITEBYTECODE=1 SNUGPY_COMMIT="$COMMIT" SNUGPY_CONDA_PREFIX="$TC" LD_LIBRARY_PATH="$TC/lib")
ENVS=(env -i PATH="/usr/bin:/bin" LC_ALL=C HOME="$SHM/home" TMPDIR="$SHM/tmp" PYTHONDONTWRITEBYTECODE=1 LD_LIBRARY_PATH="$TC/lib")  # for the built python: no PYTHONPATH
STATIC="$SHM/ws/out/v3.14.9/linux-x86_64/static-lean/bin/python3"
run mkdir -p "$SHM/home" "$SHM/tmp"
WRAP=(taskset -c "$BUILD_CORES" nice -n 19 ionice -c3)
echo "== build baseline-ref static-lean (one build, 4 jobs); /dev/shm watcher caps $SHM at 6144 MB"
WATCH=
if [ "$DRY" != 1 ]; then
  ( while sleep 15; do u=$(du -sm "$SHM" 2>/dev/null | cut -f1); echo "$(date -u +%T) ${u:-0}" >> "$OUT/shm-usage.txt"
      if [ "${u:-0}" -gt 6144 ]; then echo "over cap ${u} MB" > "$OUT/quota-kill.txt"; kill_session TERM "$BASHPID"; break; fi; done ) &
  WATCH=$!
fi
if ! run bash -c "set -o pipefail; cd '$SHM/ws' && /usr/bin/time -v ${WRAP[*]} timeout -k 30 1800 ${ENVV[*]} '$TC/bin/python3' -m snugpy_build.cli build 3.14 static-lean linux-x86_64 --jobs 4 > '$OUT/build.log' 2>&1"; then
  tail -3 "$OUT/build.log" 2>/dev/null || true
  fail "build step failed (see $OUT/build.log)" 4
fi
run tail -3 "$OUT/build.log"
if [ "$DRY" != 1 ]; then cp "$SHM/baseline-patch.json" "$OUT/baseline-patch.json"; fi
if [ "$DRY" != 1 ]; then
  [ -n "$WATCH" ] && kill "$WATCH" 2>/dev/null || true
  [ ! -e "$OUT/quota-kill.txt" ] || fail "/dev/shm cap exceeded during the build" 5
  echo "shm after build: $(du -sm "$SHM" | cut -f1) MB" | tee -a "$OUT/shm-usage.txt"
  freeze_check > "$OUT/freeze-check-post-build.txt" || fail "frozen base changed during the build" 7
fi
echo "== size/startup/RSS metrics"
run bash -c "set -o pipefail; cd '$SHM/ws' && ${WRAP[*]} timeout -k 30 900 ${ENVV[*]} '$TC/bin/python3' -m snugpy_build.cli measure 3.14 static-lean linux-x86_64 > '$OUT/measure.log' 2>&1 && cp results/v3.14.9/linux-x86_64/static-lean/metrics.json '$OUT/metrics.json'" || fail "measure step failed (see $OUT/measure.log)" 5
echo "== T2 dev list: per-module time and flakiness (3 runs; test failures are data, not script errors)"
for i in 1 2 3; do
  run bash -c "set -o pipefail; cd '$SHM/ws' && /usr/bin/time -f '%e s' ${WRAP[*]} timeout -k 30 1200 ${ENVS[*]} '$STATIC' -m test -j2 --timeout 300 --junit-xml '$OUT/regrtest-$i.xml' \$(grep -v '^#' '$CODE/research/v1_scale/snugpy/protocol/regrtest_dev.txt') > '$OUT/regrtest-$i.log' 2>&1 || true"
done
echo "== noise floor: baseline-vs-baseline, two sessions (cores $TIME_CORES, after the build)"
for s in s0 s1; do
  run env LD_LIBRARY_PATH="$TC/lib" taskset -c "$TIME_CORES" timeout -k 30 1800 "$PY" -m research.v1_scale.snugpy.timing_ab --cand "$STATIC" \
      --base "$STATIC" --pairs 10 --workloads dev --out "$OUT/noise-$s.json" || fail "noise session $s failed" 6
done
echo "== held-out kit: record checksums on baseline-ref (3.14.9) and compare with the kit's EXPECTED (3.12 values)"
run bash -c "set -o pipefail; : > '$OUT/heldout-record.txt'; for k in json regex sqlite zlib decimal heap ast csv; do ${ENVS[*]} taskset -c $TIME_CORES timeout -k 30 300 '$STATIC' '$CODE/research/v1_scale/snugpy/heldout/kernels.py' \$k --record >> '$OUT/heldout-record.txt' 2>&1 || echo \"\$k FAILED\" >> '$OUT/heldout-record.txt'; done"
HC_RC=0
run "$PY" "$CODE/research/v1_scale/snugpy/protocol/heldout_compare.py" "$OUT/heldout-record.txt" "$OUT/heldout-baseline.json" || HC_RC=$?
echo "== cleanup (outputs stay in $OUT; the /dev/shm tree is removed)"
run chmod -R u+w "$SHM"
run rm -rf "$SHM"
if [ "$HC_RC" != 0 ]; then echo "P0 recorded everything but held-out checksums differ from the kit's EXPECTED (exit 3); update them in a reviewed commit" >&2; exit 3; fi
echo "P0 done. Next: write MANIFEST.json (python -m research.v1_scale.snugpy.manifest <base manifest sha>) after reading $OUT."
