#!/usr/bin/env bash
# P0 for the SnugPy flagship (protocol section 11): baseline-ref build + measure + oracle timings + noise floor.
# NO agents, NO model calls. Runs ONLY on lambda10, needs MANSIO_STAGE_D_APPROVAL=1. Use `P0_DRY=1` to print the steps.
# One build with 4 jobs on cores 36-47 (nice 19, ionice -c3); timing sessions on cores 12-15 strictly AFTER the build
# (never concurrent with our builds); /dev/shm work tree capped by the quota check and deleted at the end.
set -euo pipefail
BASE=${SNUGPY_BASE:-/var/tmp/pding/snugpy-flagship/base/snugpy}
CODE=${SNUGPY_CODE:-/var/tmp/pding/snugpy-flagship/code}
OUT=${P0_OUT:-/var/tmp/pding/snugpy-flagship/p0}
SHM=${P0_SHM:-/dev/shm/snugpy-flagship/p0}
TC=${SNUGPY_TOOLCHAIN:-/homes/pding/ml_lab/envs/snugpy}
PY=${HARNESS_PY:-/homes/pding/ml_lab/envs/pyco/bin/python3.12}
BUILD_CORES=${BUILD_CORES:-36-47}
TIME_CORES=${TIME_CORES:-12-15}
run() { echo "+ $*"; if [ "${P0_DRY:-0}" != 1 ]; then "$@"; fi; }
if [ "${P0_DRY:-0}" != 1 ]; then
  [ "$(hostname)" = lambda10 ] || { echo "P0 runs only on lambda10 (host=$(hostname))" >&2; exit 2; }
  [ "${MANSIO_STAGE_D_APPROVAL:-}" = 1 ] || { echo "needs MANSIO_STAGE_D_APPROVAL=1" >&2; exit 2; }
  case "$SHM" in /dev/shm/*) ;; *) echo "SHM must be under /dev/shm" >&2; exit 2;; esac
  for d in "$SHM" "$OUT"; do case "$d" in "$BASE"|"$BASE"/*) echo "refusing to write under the frozen base" >&2; exit 2;; esac; done
fi
export PYTHONPATH="$CODE"
mkdir -p "$OUT"
echo "== freeze check (sha256 manifest of the base)"
run bash -c "cd '$BASE' && sha256sum -c --quiet ../MANIFEST.sha256 && echo base-manifest-ok | tee '$OUT/freeze-check.txt'"
echo "== isolated copied workspace"
run "$PY" -c "from research.v1_scale.snugpy.live_backend import copy_workspace, quota_ok; import sys; ok, used = quota_ok('/dev/shm/snugpy-flagship', 700); sys.exit(0 if ok else 3); " 
run "$PY" -c "from research.v1_scale.snugpy.live_backend import copy_workspace; copy_workspace('$BASE', '$SHM/ws')"
ENVV=(env -i PATH="$TC/bin:/usr/bin:/bin" LC_ALL=C HOME="$SHM/home" TMPDIR="$SHM/tmp" PYTHONPATH="$SHM/ws" PYTHONDONTWRITEBYTECODE=1)
run mkdir -p "$SHM/home" "$SHM/tmp"
WRAP=(taskset -c "$BUILD_CORES" nice -n 19 ionice -c3)
echo "== build baseline-ref static-lean (one build, 4 jobs)"
run bash -c "cd '$SHM/ws' && /usr/bin/time -v ${WRAP[*]} timeout 1800 ${ENVV[*]} '$TC/bin/python3' -m snugpy_build.cli build 3.14 static-lean linux-x86_64 --jobs 4 > '$OUT/build.log' 2>&1; tail -3 '$OUT/build.log'"
echo "== size/startup/RSS metrics"
run bash -c "cd '$SHM/ws' && ${WRAP[*]} timeout 900 ${ENVV[*]} '$TC/bin/python3' -m snugpy_build.cli measure 3.14 static-lean linux-x86_64 > '$OUT/measure.log' 2>&1 && cp results/v3.14.9/linux-x86_64/static-lean/metrics.json '$OUT/metrics.json'"
echo "== T2 dev list: per-module time and flakiness (3 runs)"
for i in 1 2 3; do
  run bash -c "cd '$SHM/ws' && /usr/bin/time -f '%e s' ${WRAP[*]} timeout 1200 ${ENVV[*]} out/v3.14.9/linux-x86_64/static-lean/bin/python3 -m test -j2 --timeout 300 --junit-xml '$OUT/regrtest-$i.xml' \$(grep -v '^#' '$CODE/research/v1_scale/snugpy/protocol/regrtest_dev.txt') > '$OUT/regrtest-$i.log' 2>&1 || true"
done
echo "== noise floor: baseline-vs-baseline, two sessions (cores $TIME_CORES, after the build)"
for s in s0 s1; do
  run taskset -c "$TIME_CORES" "$PY" -m research.v1_scale.snugpy.timing_ab --cand "$SHM/ws/out/v3.14.9/linux-x86_64/static-lean/bin/python3" \
      --base "$SHM/ws/out/v3.14.9/linux-x86_64/static-lean/bin/python3" --pairs 10 --workloads dev --out "$OUT/noise-$s.json"
done
echo "== held-out kit: confirm checksums on baseline-ref"
run bash -c "for k in json regex sqlite zlib decimal heap ast csv; do taskset -c $TIME_CORES '$SHM/ws/out/v3.14.9/linux-x86_64/static-lean/bin/python3' '$CODE/research/v1_scale/snugpy/heldout/kernels.py' \$k; done | tee '$OUT/heldout-check.txt'"
echo "== cleanup (outputs stay in $OUT; the /dev/shm tree is removed)"
run rm -rf "$SHM"
echo "P0 done. Next: write MANIFEST.json (python -m research.v1_scale.snugpy.manifest <base manifest sha>) after reading $OUT."
