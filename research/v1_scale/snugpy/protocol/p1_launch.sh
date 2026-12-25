#!/usr/bin/env bash
# P1 launcher for the SnugPy flagship (free models; protocol section 10, SNUGPY_P1_PROTOCOL.md). Runs ONLY on lambda10 and needs
# MANSIO_STAGE_D_APPROVAL=1. P1_DRY=1 prints the plan and creates nothing. Steps (P1_STEP):
#   baseline : build the persistent baseline-ref interpreter (static-lean + baseline_patch, same recipe as P0), keep it under
#              $ROOT/baseline-ref, write its sha256 manifest, compare the patch record with the P0 pin. NO model calls, no key.
#   cells    : run the cells listed in P1_CELLS ("ARM:AGENTS:DIFF ...", sequential; stop at the first failed/halted cell).
# Key handling (cells only): the script makes a mode-600 FIFO in a mode-700 dir and waits for the key on it; the operator pipes
# the ONE variable ROSETTA_API_KEY from the env file into `cat > $RUN/.keyfifo` over `ssh -T` (stdin only). The key is read
# with the shell builtin `read`, exported, and exists nowhere else: not on a command line, not in a file, not in a log.
# Cores: agents/oracle builds on 36-47 (nice, ionice via the backend wrap), timing on 12-15 under the exclusive phase lock.
# Never touches CPUs 0-11/24-35, /var/tmp/pding/a7, /var/tmp/pding/mansio-v1-scale, /tmp/pding-gwbench-phase2.
set -euo pipefail
# own session; `setsid -w` waits for the child when setsid has to fork, so the caller sees the real exit code
if [ -z "${P1_SESSION:-}" ] && [ "${P1_DRY:-0}" != 1 ]; then exec env P1_SESSION=1 setsid -w bash "$0" "$@"; fi
unset MANSIO_ALLOW_LOCAL_SMOKE   # local-smoke bypass never reaches a launcher-started process
ROOT=/var/tmp/pding/snugpy-flagship   # pinned: no environment override
BASE=${SNUGPY_BASE:-$ROOT/base/snugpy}
CODE=${SNUGPY_CODE:-$ROOT/code}
TC=${SNUGPY_TOOLCHAIN:-/homes/pding/ml_lab/envs/snugpy}
PY=${HARNESS_PY:-/homes/pding/ml_lab/envs/pyco/bin/python3.12}
STEP=${P1_STEP:-}
RUNID=${P1_RUNID:-p1c-$(date -u +%Y%m%dT%H%M%SZ)}
RUN=${P1_OUT:-$ROOT/runs/$RUNID}
[[ "$RUNID" =~ ^p1c-[A-Za-z0-9_.-]+$ ]] || fail "Amendment 8 requires a new p1c-* run label" 2
SHM=${P1_SHM:-/dev/shm/snugpy-flagship/p1}
BASEREF=${P1_BASEREF:-$ROOT/baseline-ref}
BUILD_CORES=36-47   # pinned (A7 owns 0-11); no environment override
MODELS=${P1_MODELS:-mansio/nemochonk-flash}
PRICE=${P1_PRICE_FILE:-$ROOT/free-zero-rates.json}
MANSIO_SHA=${MANSIO_SHA:-}
MANSIO_REPO=${MANSIO_REPO:-}   # live: must be $ROOT/mansio-runtime (checked below)
P0DIR=$CODE/research/v1_scale/results/snugpy/p0
COMMIT=f940dd53d16315c5a055e9252037a7c6627c683c
DRY=${P1_DRY:-0}
KEY_WAIT_S=${P1_KEY_WAIT_S:-600}
export PYTHONDONTWRITEBYTECODE=1
fail() { echo "P1 FAILED: $*" >&2; exit "${2:-4}"; }
run() { echo "+ $*"; if [ "$DRY" != 1 ]; then "$@" & local rp=$!; wait "$rp"; fi; }
case "$STEP" in baseline|cells) ;; *) echo "P1_STEP must be baseline or cells" >&2; exit 2;; esac

if [ "$DRY" != 1 ]; then
  # every path/tool variable is pinned to its known value on a live run (overrides exist only for dry-run tests)
  [ "$BASE" = "$ROOT/base/snugpy" ] || { echo "SNUGPY_BASE must be $ROOT/base/snugpy" >&2; exit 2; }
  [ "$CODE" = "$ROOT/code" ] || { echo "SNUGPY_CODE must be $ROOT/code" >&2; exit 2; }
  [ "$TC" = /homes/pding/ml_lab/envs/snugpy ] || { echo "SNUGPY_TOOLCHAIN must be /homes/pding/ml_lab/envs/snugpy" >&2; exit 2; }
  [ "$PY" = /homes/pding/ml_lab/envs/pyco/bin/python3.12 ] || { echo "HARNESS_PY must be the pyco python3.12" >&2; exit 2; }
  [ "$PRICE" = "$ROOT/free-zero-rates.json" ] || { echo "P1_PRICE_FILE must be $ROOT/free-zero-rates.json" >&2; exit 2; }
  [ -z "$MANSIO_REPO" ] || [ "$MANSIO_REPO" = "$ROOT/mansio-runtime" ] || { echo "MANSIO_REPO must be $ROOT/mansio-runtime" >&2; exit 2; }
  [ "$(hostname)" = lambda10 ] || { echo "P1 runs only on lambda10 (host=$(hostname))" >&2; exit 2; }
  [ "${MANSIO_STAGE_D_APPROVAL:-}" = 1 ] || { echo "needs MANSIO_STAGE_D_APPROVAL=1" >&2; exit 2; }
  case "$SHM" in /dev/shm/snugpy-flagship/?*) ;; *) echo "P1_SHM must be /dev/shm/snugpy-flagship/<sub>" >&2; exit 2;; esac
  case "$RUN" in "$ROOT"/runs/?*) ;; *) echo "P1_OUT must be $ROOT/runs/<sub>" >&2; exit 2;; esac
  case "$BASEREF" in "$ROOT"/baseline-ref*) ;; *) echo "P1_BASEREF must be under $ROOT/baseline-ref" >&2; exit 2;; esac
  case "$SHM$RUN$BASEREF" in *..*) echo "no .. in paths" >&2; exit 2;; esac
  [ "$(ps -o sid= -p $$ | tr -d ' ')" = "$$" ] || { echo "not a session leader (P1_SESSION preset?); refusing: cleanup would signal nothing" >&2; exit 2; }
  [ -x /usr/bin/time ] || { echo "missing /usr/bin/time" >&2; exit 2; }
  for t in gcc clang ld.lld make patchelf python3; do [ -x "$TC/bin/$t" ] || { echo "missing $TC/bin/$t" >&2; exit 2; }; done
  [ ! -w "$BASE/sources" ] || { echo "frozen base is writable; refusing" >&2; exit 2; }
  avail=$(df -m --output=avail /dev/shm | tail -1 | tr -d ' '); [ "$avail" -ge 10240 ] || { echo "/dev/shm has only ${avail} MB free (need >= 10240)" >&2; exit 2; }
  [ -d "$CODE/research/v1_scale/snugpy" ] || { echo "SNUGPY_CODE=$CODE has no adapter (deploy the reviewed head first)" >&2; exit 2; }
  [ -f "$P0DIR/baseline-patch.json" ] || { echo "P0 results missing in $P0DIR" >&2; exit 2; }
  # no other P1/P0 of ours may run (two copies would delete each other's trees)
  mysid=$(ps -o sid= -p $$ | tr -d ' '); others=0
  for p in $(pgrep -f '^(/usr/bin/)?bash .*(p1_launch|p0_baseline)\.sh' || true); do
    s=$(ps -o sid= -p "$p" 2>/dev/null | tr -d ' ') || s=   # empty = already gone: pgrep's own command-substitution subshell (same cmdline as this script) exits before ps runs
    [ -z "$s" ] || [ "$s" = "$mysid" ] || others=$((others + 1))
  done
  [ "$others" -le 0 ] || { echo "another P0/P1 launcher is running ($others); refusing" >&2; exit 2; }
fi

kill_session() {
  local sig=$1 keep=${2:-} p; local -a pids
  mapfile -t pids < <(pgrep -s $$ 2>/dev/null || true)
  for p in "${pids[@]}"; do [ "$p" = "$$" ] || [ "$p" = "$keep" ] || kill -"$sig" "$p" 2>/dev/null || true; done
}
cleanup() {
  local rc=$?
  trap - EXIT INT TERM HUP
  if [ "$DRY" != 1 ]; then
    [ -n "${WATCH:-}" ] && kill "$WATCH" 2>/dev/null || true
    kill_session TERM; sleep 3; kill_session KILL; sleep 1
    [ -e "$SHM" ] && { chmod -R u+w "$SHM" 2>/dev/null || true; rm -rf "$SHM"; }
    [ -n "${FIFO:-}" ] && rm -f "$FIFO" 2>/dev/null || true
  fi
  exit $rc
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP
if [ "$DRY" != 1 ]; then mkdir -p "$RUN" "$SHM"; chmod 700 "$RUN"; fi
export PYTHONPATH="$CODE"

watch_shm() {  # whole-run cap on the /dev/shm tree (the backend also checks a per-build quota)
  ( while sleep 20; do u=$(du -sm "$SHM" 2>/dev/null | cut -f1); echo "$(date -u +%T) ${u:-0}" >> "$RUN/shm-usage.txt"
      if [ "${u:-0}" -gt 6144 ]; then echo "over cap ${u} MB" > "$RUN/quota-kill.txt"; kill_session TERM "$BASHPID"; break; fi; done ) &
  WATCH=$!
}
freeze_check() { ( cd "$BASE" && sha256sum -c --quiet ../MANIFEST.sha256 ) && echo base-manifest-ok; }

echo "== frozen base manifest"
if [ "$DRY" = 1 ]; then echo "+ (cd '$BASE' && sha256sum -c --quiet ../MANIFEST.sha256)"; else timeout -k 10 900 bash -c "cd '$BASE' && sha256sum -c --quiet ../MANIFEST.sha256 && echo base-manifest-ok" | tee "$RUN/freeze-check.txt"; fi

if [ "$STEP" = baseline ]; then
  [ "$DRY" = 1 ] || { [ ! -e "$BASEREF" ] || fail "$BASEREF already exists (never overwritten)" 2; }
  ENVV=(env -i PATH="$TC/bin:/usr/bin:/bin" LC_ALL=C HOME="$SHM/home" TMPDIR="$SHM/tmp" PYTHONPATH="$SHM/ws" PYTHONDONTWRITEBYTECODE=1 SNUGPY_COMMIT="$COMMIT" SNUGPY_CONDA_PREFIX="$TC" LD_LIBRARY_PATH="$TC/lib")
  echo "== baseline-ref workspace + amendment-1 patch"
  run timeout -k 10 600 "$PY" -c "from research.v1_scale.snugpy.live_backend import copy_workspace; copy_workspace('$BASE', '$SHM/ws')"
  run mkdir -p "$SHM/home" "$SHM/tmp"
  run timeout -k 10 60 "$PY" -m research.v1_scale.snugpy.baseline_patch "$SHM/ws" "$RUN/baseline-patch.json"
  if [ "$DRY" != 1 ]; then watch_shm; fi
  echo "== build baseline-ref static-lean (one build, 4 jobs)"
  run bash -c "set -o pipefail; cd '$SHM/ws' && /usr/bin/time -v taskset -c $BUILD_CORES nice -n 19 ionice -c3 timeout -k 30 1800 ${ENVV[*]} '$TC/bin/python3' -m snugpy_build.cli build 3.14 static-lean linux-x86_64 --jobs 4 > '$RUN/build.log' 2>&1" || fail "baseline build failed (see $RUN/build.log)" 4
  if [ "$DRY" != 1 ]; then
    kill "$WATCH" 2>/dev/null || true; WATCH=
    [ ! -e "$RUN/quota-kill.txt" ] || fail "/dev/shm cap exceeded" 5
    freeze_check > "$RUN/freeze-check-post-build.txt" || fail "frozen base changed during the build" 7
    PIN=$(python3 -c "import json;print(json.load(open('$P0DIR/baseline-patch.json'))['profiles_sha256_after'])")
    GOT=$(python3 -c "import json;print(json.load(open('$RUN/baseline-patch.json'))['profiles_sha256_after'])")
    [ "$PIN" = "$GOT" ] || fail "patched profiles.toml sha256 $GOT != P0 pin $PIN" 8
  fi
  echo "== measure the rebuilt interpreter (same measure path as P0) and compare core_stripped_bytes with the P0 pin"
  WRAP=(taskset -c "$BUILD_CORES" nice -n 19 ionice -c3)
  run bash -c "set -o pipefail; cd '$SHM/ws' && ${WRAP[*]} timeout -k 30 900 ${ENVV[*]} '$TC/bin/python3' -m snugpy_build.cli measure 3.14 static-lean linux-x86_64 > '$RUN/measure.log' 2>&1 && cp results/v3.14.9/linux-x86_64/static-lean/metrics.json '$RUN/metrics.json'" || fail "baseline measure failed (see $RUN/measure.log)" 5
  if [ "$DRY" != 1 ]; then
    PINB=$(python3 -c "import json;print(json.load(open('$P0DIR/metrics.json'))['core_stripped_bytes'])")
    GOTB=$(python3 -c "import json;print(json.load(open('$RUN/metrics.json'))['core_stripped_bytes'])")
    [ -n "$PINB" ] && [ "$PINB" = "$GOTB" ] || fail "rebuilt baseline core_stripped_bytes $GOTB != P0 pin $PINB (baseline not reproduced)" 8
    echo "baseline core_stripped_bytes reproduced: $GOTB"
  fi
  echo "== keep the interpreter prefix (the /dev/shm tree is deleted on exit)"
  run mkdir -p "$BASEREF"
  run cp -a "$SHM/ws/out/v3.14.9/linux-x86_64/static-lean" "$BASEREF/prefix"
  run cp "$RUN/baseline-patch.json" "$BASEREF/baseline-patch.json"
  run bash -c "set -o pipefail; cd '$BASEREF' && find prefix -type f -print0 | sort -z | xargs -0 sha256sum > prefix.sha256 && chmod -R a-w prefix"
  run env -i PATH=/usr/bin:/bin LD_LIBRARY_PATH="$TC/lib" "$BASEREF/prefix/bin/python3" -c "import asyncio, ssl, sqlite3, ctypes; print('baseline-ref imports ok')"
  run bash -c "sha256sum '$BASEREF/prefix/bin/python3' > '$BASEREF/interpreter.sha256' && cp '$BASEREF/interpreter.sha256' '$RUN/interpreter.sha256'"
  echo "P1 baseline done: interpreter $BASEREF/prefix/bin/python3"
  exit 0
fi

# ---- cells ----
[ -n "${P1_CELLS:-}" ] || fail "P1_CELLS is empty" 2
[ -n "$MANSIO_SHA" ] && [ -n "$MANSIO_REPO" ] || fail "MANSIO_SHA and MANSIO_REPO are required (pinned Mansio runtime; proposal 70d87804)" 2
[ "$DRY" = 1 ] || { [ -x "$BASEREF/prefix/bin/python3" ] || fail "run P1_STEP=baseline first ($BASEREF/prefix/bin/python3 missing)" 2; }
for m in ${MODELS//,/ }; do
  case "$m" in mansio/nemochonk-flash|mansio/ergo|mansio/nemochonk-nano) ;; *) fail "route $m is not allowed (inkling/muse/subq and unknown ids are refused)" 2;; esac
done
if [ "$DRY" != 1 ]; then
  FIFO="$RUN/.keyfifo"; mkfifo -m 600 "$FIFO"
  echo "WAITING_FOR_KEY on $FIFO (max ${KEY_WAIT_S}s); pipe ROSETTA_API_KEY over ssh -T stdin"
  exec 3<> "$FIFO"   # read-write open never blocks, so `read -t` really times out when no writer comes
  { set +x; IFS= read -r -t "$KEY_WAIT_S" -u 3 ROSETTA_API_KEY; } || fail "no key received within ${KEY_WAIT_S}s" 3
  exec 3<&-
  [ -n "$ROSETTA_API_KEY" ] || fail "empty key" 3
  [[ "$ROSETTA_API_KEY" =~ ^[A-Za-z0-9._-]+$ ]] || fail "key has characters outside [A-Za-z0-9._-] (CR/LF/space?); value not shown" 3
  export ROSETTA_API_KEY ROSETTA_CONNECT_TO=127.0.0.1:18443
  rm -f "$FIFO"; FIFO=
  watch_shm
fi
export PYTHONPATH="$MANSIO_REPO/src:$CODE"
if [ "$DRY" != 1 ]; then   # baseline-ref pin written at baseline-build time: the prefix and the interpreter must be byte-identical
  ( cd "$BASEREF" && sha256sum -c --quiet prefix.sha256 && sha256sum -c --quiet interpreter.sha256 ) || fail "baseline-ref prefix/interpreter does not match its build-time pin (refusing)" 7
  BASESHA=$(cut -d' ' -f1 "$BASEREF/interpreter.sha256")
else BASESHA=dry; fi
COMMON=(--run-label "$RUNID" --baseline-sha256 "$BASESHA" --models "$MODELS" --price-file "$PRICE" --mansio-sha "$MANSIO_SHA" --mansio-repo "$MANSIO_REPO" --base-dir "$BASE"
        --baseline-py "$BASEREF/prefix/bin/python3" --out "$RUN" --shm-root "$SHM" --limit 2)
[ "$DRY" = 1 ] && COMMON+=(--dry)
# strict validation of every cell id before anything is interpolated into a glob or a python string
VPY=$PY; [ "$DRY" != 1 ] || [ -x "$VPY" ] || VPY=python3   # a dry run may happen off lambda10 (no pyco python there)
VALID_CELLS=$("$VPY" -c "from research.v1_scale.snugpy.p1_matrix import cells; print(' '.join(f\"{c['arm']}:{c['agents']}:{c['difficulty']}\" for c in cells()))") \
  || fail "cannot load the P1 matrix" 2
read -r -a CELL_LIST <<< "$P1_CELLS"
for c in "${CELL_LIST[@]}"; do
  [[ "$c" =~ ^A[1-4]:[0-9]+:D[0-9]$ ]] && [[ " $VALID_CELLS " == *" $c "* ]] || fail "cell id '$c' is not in the P1 matrix" 2
done
for c in "${CELL_LIST[@]}"; do
  IFS=: read -r arm n diff <<< "$c"
  echo "== cell $arm n=$n $diff"
  run env LD_LIBRARY_PATH="$TC/lib" MANSIO_STAGE_D_APPROVAL=1 taskset -c "$BUILD_CORES" nice -n 10 timeout -k 60 28800 "$PY" -m research.v1_scale.snugpy.run_p1 \
      --arm "$arm" --agents "$n" --difficulty "$diff" "${COMMON[@]}" || fail "cell $arm/$n/$diff failed" 5
  if [ "$DRY" != 1 ]; then
    [ ! -e "$RUN/quota-kill.txt" ] || fail "/dev/shm cap exceeded" 5
    SR=$("$PY" -c "import json,glob;print(json.load(open(glob.glob('$RUN/p1-$diff-$arm-n$n-s*/summary.json')[0]))['stop_reason'])") \
      || fail "cell $c: summary.json missing or unreadable; stopping (fail closed)" 6
    case "$SR" in
      halt_*|agents_exited|final_cap) fail "cell $c halted ($SR; $RUN) - stopping the matrix; see summary.json" 6;;
      "") fail "cell $c: empty stop_reason (fail closed)" 6;;
      wall|max_explore|token_budget|oracle_budget) ;;
      *) fail "cell $c: unexpected stop_reason '$SR' (fail closed)" 6;;
    esac
    [ ! -e "$RUN"/p1-$diff-$arm-n$n-s*/SECRET_LEAK.txt ] || fail "cell $c: API key value found in an output file" 6
    freeze_check > "$RUN/freeze-check-after-$arm-$n-$diff.txt" || fail "frozen base changed" 7
  fi
done
echo "P1 cells done ($RUN)"
