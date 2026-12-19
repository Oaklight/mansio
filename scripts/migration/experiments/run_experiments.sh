#!/usr/bin/env bash
# Bounded functional experiment runner for Mansio v1 on lambda10.
# Runs only the tiny R0-R3 functional checks. Never runs load, stress,
# sustained concurrency, disk IO, or network benchmarks.
set -euo pipefail
umask 077

usage() {
	cat <<'USAGE'
Usage: run_experiments.sh [--help] [R0] [R1] [R2] [R3] ...

With no experiment name, runs R0 R1 R2 R3 in order.

Environment overrides:
  MANSIO_SHARED_ROOT   NFS shared root (default: $HOME/ml_lab/mansio-v1)
  MANSIO_LOCAL_ACTIVE  Local ext4 active root (default: /var/tmp/$USER/mansio-v1/active)
  MANSIO_PYTHON        Python 3.11+ (default: $HOME/ml_lab/envs/pyco/bin/python3.12)
  MANSIO_CAS_SRC       PR #595 src dir (default: $MANSIO_SHARED_ROOT/checkouts/v1-artifact-reduction/src)
  MANSIO_MAILBOX_SRC   PR #594 src dir (default: $MANSIO_SHARED_ROOT/checkouts/v1-minimal-core/src)
  MANSIO_DIAG_DIR      research/auth-diagnosis dir (default: this repo worktree)
  MANSIO_V0_ROOT       v0 archive worktree (default: $MANSIO_SHARED_ROOT/checkouts/mansio-v0-archive)
  MANSIO_CPU_AFFINITY  taskset CPU list (default: 0)
  MANSIO_NICE          nice level (default: 19)
  MANSIO_R1_SEQ        R1 sequential requests per cell (default: 10)
  MANSIO_R3_MESSAGES   R3 fixed messages per scaling cell (default: 24)

Only R0-R3 are implemented (bounded functional checks). Any other argument
exits with status 2.
USAGE
}

case "${1:-}" in
-h | --help)
	usage
	exit 0
	;;
esac

SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT_FILES=(
	"$SELF_DIR/common.py"
	"$SELF_DIR/mailbox_worker.py"
	"$SELF_DIR/r0_local_correctness.py"
	"$SELF_DIR/r1_notification_auth.py"
	"$SELF_DIR/r2_crash_redelivery.py"
	"$SELF_DIR/r3_coordination_patterns.py"
	"$SELF_DIR/run_experiments.sh"
)
SHARED_ROOT="${MANSIO_SHARED_ROOT:-$HOME/ml_lab/mansio-v1}"
LOCAL_ACTIVE="${MANSIO_LOCAL_ACTIVE:-/var/tmp/$(id -un)/mansio-v1/active}"
shared_resolved="$(readlink -m "$SHARED_ROOT")"
active_resolved="$(readlink -m "$LOCAL_ACTIVE")"
PYTHON_BIN="${MANSIO_PYTHON:-$HOME/ml_lab/envs/pyco/bin/python3.12}"
CAS_SRC="${MANSIO_CAS_SRC:-$shared_resolved/checkouts/v1-artifact-reduction/src}"
MAILBOX_SRC="${MANSIO_MAILBOX_SRC:-$shared_resolved/checkouts/v1-minimal-core/src}"
V0_ROOT="${MANSIO_V0_ROOT:-$shared_resolved/checkouts/mansio-v0-archive}"
CPU_AFFINITY="${MANSIO_CPU_AFFINITY:-0}"
NICE_LEVEL="${MANSIO_NICE:-19}"
SEQ_PER_CELL="${MANSIO_R1_SEQ:-10}"
R3_MESSAGES="${MANSIO_R3_MESSAGES:-24}"
DIAG_DIR="${MANSIO_DIAG_DIR:-$(cd "$SELF_DIR/../../.." && pwd)/research/auth-diagnosis}"
shared_fs="$(findmnt -no FSTYPE -T "$shared_resolved" 2>/dev/null || true)"
case "$shared_fs" in
nfs | nfs4) ;;
*)
	printf 'ERROR: shared root %s is not NFS (%s)\n' "$shared_resolved" "${shared_fs:-unknown}" >&2
	exit 1
	;;
esac
active_fs="$(findmnt -no FSTYPE -T "$active_resolved" 2>/dev/null || true)"
if [ "$active_fs" != "ext4" ]; then
	printf 'ERROR: active root %s is not ext4 (%s)\n' "$active_resolved" "${active_fs:-unknown}" >&2
	exit 1
fi
for path in "$PYTHON_BIN" "$CAS_SRC/mansio_v1/artifacts.py" "$MAILBOX_SRC/mansio_v1/mailbox.py" "$DIAG_DIR/server.py"; do
	if [ ! -e "$path" ]; then
		printf 'ERROR: required path missing: %s\n' "$path" >&2
		exit 1
	fi
done
if [ ! -d "$V0_ROOT/packages/mansio/src" ]; then
	printf 'ERROR: v0 archive worktree missing: %s\n' "$V0_ROOT" >&2
	exit 1
fi

RESULTS_DIR="$shared_resolved/results/lambda10-v1"
LOGS_DIR="$shared_resolved/logs/lambda10-v1"
mkdir -p "$RESULTS_DIR" "$LOGS_DIR"
chmod 700 "$RESULTS_DIR" "$LOGS_DIR"

# ulimit bounds for every bounded functional run: 120 s CPU, 2 GiB virtual
# memory, 256 open files, 64 MiB max file size. taskset/nice bound host impact.
LIMITS=(taskset -c "$CPU_AFFINITY" nice -n "$NICE_LEVEL" bash -c 'ulimit -t 120; ulimit -v 2097152; ulimit -n 256; ulimit -f 65536; exec "$@"' _)

run_limited() {
	local log_path="$1"
	shift
	(
		export PYTHONDONTWRITEBYTECODE=1
		export PYTHONNOUSERSITE=1
		export TMPDIR="$active_resolved"
		"${LIMITS[@]}" "$@" >"$log_path" 2>&1
	)
}

if [ "$#" -eq 0 ]; then
	set -- R0 R1 R2 R3
fi

run_manifest() {
	local exp="$1"
	local cmd="$2"
	local src=""
	local commit=""
	case "$exp" in
	R0) src="$SELF_DIR/r0_local_correctness.py" ;;
	R1) src="$SELF_DIR/r1_notification_auth.py" ;;
	R2) src="$SELF_DIR/r2_crash_redelivery.py" ;;
	R3) src="$SELF_DIR/r3_coordination_patterns.py" ;;
	esac
	commit="$(git -C "$V0_ROOT" rev-parse --short=12 HEAD 2>/dev/null || printf unknown)"
	MANSIO_MANIFEST_SCRIPTS="${SCRIPT_FILES[*]}" "$PYTHON_BIN" -B - "$exp" "$src" "$cmd" "$RESULTS_DIR" "$commit" <<'PY'
import hashlib, json, os, platform, socket, subprocess, sys, time
from pathlib import Path

exp, src, cmd, results_dir, v0_commit = sys.argv[1:6]

def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()

def dirty_tree(path):
    try:
        out = subprocess.check_output(
            ["git", "-C", path, "status", "--porcelain"], text=True, timeout=10
        )
        return bool(out.strip())
    except Exception:
        return None

def git(path, *args):
    try:
        return subprocess.check_output(["git", "-C", path, *args], text=True, timeout=10).strip()
    except Exception:
        return "unknown"

def py_version(py):
    try:
        out = subprocess.check_output([py, "-c", "import sys,sqlite3; print(sys.version.split()[0], sqlite3.sqlite_version)"], text=True, timeout=10).strip()
        return out.split()
    except Exception:
        return ["unknown", "unknown"]

py = os.environ.get("MANSIO_PYTHON", os.path.expanduser("~/ml_lab/envs/pyco/bin/python3.12"))
shared = os.environ.get("MANSIO_SHARED_ROOT", os.path.expanduser("~/ml_lab/mansio-v1"))
active = os.environ.get("MANSIO_LOCAL_ACTIVE", f"/var/tmp/{os.environ.get('USER','pding')}/mansio-v1/active")
cas_src = os.environ.get("MANSIO_CAS_SRC", f"{shared}/checkouts/v1-artifact-reduction/src")
mbox_src = os.environ.get("MANSIO_MAILBOX_SRC", f"{shared}/checkouts/v1-minimal-core/src")
v0_root = os.environ.get("MANSIO_V0_ROOT", f"{shared}/checkouts/mansio-v0-archive")
pver, pysqlite = py_version(py)
def fs(path):
    try:
        return subprocess.check_output(["findmnt", "-no", "FSTYPE,SOURCE", "-T", path], text=True, timeout=10).strip()
    except Exception:
        return "unknown"
manifest = {
    "experiment": exp,
    "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    "host": socket.gethostname(),
    "platform": platform.platform(),
    "kernel": platform.release(),
    "python": pver,
    "python_bin": py,
    "sqlite": pysqlite,
    "source_script": src,
    "command": cmd,
    "source_commits": {
        "mansio_checkout_shared": git(f"{shared}/checkouts/mansio-v1", "rev-parse", "--short=12", "HEAD"),
        "pr595_artifact_reduction_src": git(cas_src, "rev-parse", "--short=12", "HEAD"),
        "pr594_minimal_core_src": git(mbox_src, "rev-parse", "--short=12", "HEAD"),
        "v0_archive_worktree": v0_commit,
        "experiment_script_dir": git(os.path.dirname(src), "rev-parse", "--short=12", "HEAD"),
    },
    "paths": {
        "shared_root": shared,
        "shared_fs": fs(shared),
        "active_root": active,
        "active_fs": fs(active),
        "cas_src": cas_src,
        "mailbox_src": mbox_src,
        "v0_root": v0_root,
        "results_dir": os.path.realpath(results_dir),
    },
    "parameters": {
        "r1_seq_per_cell": os.environ.get("MANSIO_R1_SEQ", "10"),
        "r3_messages": os.environ.get("MANSIO_R3_MESSAGES", "24"),
    },
    "script_sha256": {
        Path(p).name: sha256_file(p)
        for p in os.environ.get("MANSIO_MANIFEST_SCRIPTS", "").split()
        if p and os.path.isfile(p)
    },
    "worktree_dirty": {
        "experiment_script_dir": dirty_tree(os.path.dirname(src)),
        "pr595_artifact_reduction_src": dirty_tree(cas_src),
        "pr594_minimal_core_src": dirty_tree(mbox_src),
    },
    "resource_limits": {
        "cpu_affinity": os.environ.get("MANSIO_CPU_AFFINITY", "0"),
        "nice": os.environ.get("MANSIO_NICE", "19"),
        "ulimit_cpu_seconds": 120,
        "ulimit_virtual_memory_kib": 2097152,
        "ulimit_open_files": 256,
        "ulimit_file_size_kib": 65536,
        "concurrency_requests": 0,
        "sustained_load_benchmarks": False,
    },
    "safety": {
        "site_policy_confirmed": False,
        "live_sqlite_on_nfs": False,
        "load_or_stress_benchmarks_run": False,
    },
}
out = Path(results_dir) / f"manifest-{exp.lower()}.json"
tmp = out.with_name(out.name + ".tmp")
tmp.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
os.replace(tmp, out)
print(f"MANIFEST {exp} -> {out}")
PY
}

FAILED_EXPS=()
for exp in "$@"; do
	rc=0
	log_path="$LOGS_DIR/${exp,,}-$(date -u +%Y%m%dT%H%M%SZ).log"
	out_json="$RESULTS_DIR/${exp,,}.json"
	printf '\n== %s (%s) ==\n' "$exp" "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
	case "$exp" in
	R0)
		cmd="$PYTHON_BIN -B $SELF_DIR/r0_local_correctness.py --shared-root $shared_resolved --active-root $active_resolved --cas-src $CAS_SRC --mailbox-src $MAILBOX_SRC --out $out_json"
		export MANSIO_PYTHON="$PYTHON_BIN" MANSIO_SHARED_ROOT="$shared_resolved" MANSIO_LOCAL_ACTIVE="$active_resolved" MANSIO_CAS_SRC="$CAS_SRC" MANSIO_MAILBOX_SRC="$MAILBOX_SRC" MANSIO_V0_ROOT="$V0_ROOT"
		run_manifest "$exp" "$cmd"
		run_limited "$log_path" "$PYTHON_BIN" -B "$SELF_DIR/r0_local_correctness.py" \
			--shared-root "$shared_resolved" --active-root "$active_resolved" \
			--cas-src "$CAS_SRC" --mailbox-src "$MAILBOX_SRC" --out "$out_json" || rc=$?
		;;
	R1)
		cmd="$PYTHON_BIN -B $SELF_DIR/r1_notification_auth.py --v0-root $V0_ROOT --diag-dir $DIAG_DIR --active-root $active_resolved --shared-root $shared_resolved --seq $SEQ_PER_CELL --out $out_json"
		export MANSIO_PYTHON="$PYTHON_BIN" MANSIO_SHARED_ROOT="$shared_resolved" MANSIO_LOCAL_ACTIVE="$active_resolved" MANSIO_CAS_SRC="$CAS_SRC" MANSIO_MAILBOX_SRC="$MAILBOX_SRC" MANSIO_V0_ROOT="$V0_ROOT"
		run_manifest "$exp" "$cmd"
		run_limited "$log_path" "$PYTHON_BIN" -B "$SELF_DIR/r1_notification_auth.py" \
			--v0-root "$V0_ROOT" --diag-dir "$DIAG_DIR" \
			--active-root "$active_resolved" --shared-root "$shared_resolved" \
			--seq "$SEQ_PER_CELL" --out "$out_json" || rc=$?
		;;
	R2)
		cmd="$PYTHON_BIN -B $SELF_DIR/r2_crash_redelivery.py --active-root $active_resolved --shared-root $shared_resolved --mailbox-src $MAILBOX_SRC --out $out_json"
		export MANSIO_PYTHON="$PYTHON_BIN" MANSIO_SHARED_ROOT="$shared_resolved" MANSIO_LOCAL_ACTIVE="$active_resolved" MANSIO_CAS_SRC="$CAS_SRC" MANSIO_MAILBOX_SRC="$MAILBOX_SRC" MANSIO_V0_ROOT="$V0_ROOT"
		run_manifest "$exp" "$cmd"
		run_limited "$log_path" "$PYTHON_BIN" -B "$SELF_DIR/r2_crash_redelivery.py" \
			--active-root "$active_resolved" --shared-root "$shared_resolved" \
			--mailbox-src "$MAILBOX_SRC" --out "$out_json" || rc=$?
		;;
	R3)
		cmd="$PYTHON_BIN -B $SELF_DIR/r3_coordination_patterns.py --active-root $active_resolved --shared-root $shared_resolved --mailbox-src $MAILBOX_SRC --messages $R3_MESSAGES --out $out_json"
		export MANSIO_PYTHON="$PYTHON_BIN" MANSIO_SHARED_ROOT="$shared_resolved" MANSIO_LOCAL_ACTIVE="$active_resolved" MANSIO_CAS_SRC="$CAS_SRC" MANSIO_MAILBOX_SRC="$MAILBOX_SRC" MANSIO_V0_ROOT="$V0_ROOT"
		run_manifest "$exp" "$cmd"
		run_limited "$log_path" "$PYTHON_BIN" -B "$SELF_DIR/r3_coordination_patterns.py" \
			--active-root "$active_resolved" --shared-root "$shared_resolved" \
			--mailbox-src "$MAILBOX_SRC" --messages "$R3_MESSAGES" --out "$out_json" || rc=$?
		;;
	*)
		printf 'ERROR: unknown experiment: %s\n' "$exp" >&2
		exit 2
		;;
	esac
	if [ "$rc" -ne 0 ]; then
		FAILED_EXPS+=("$exp(rc=$rc)")
		printf 'FAILED %s rc=%s log=%s\n' "$exp" "$rc" "$log_path" >&2
	else
		printf 'log=%s\n' "$log_path"
	fi
done
if [ "${#FAILED_EXPS[@]}" -gt 0 ]; then
	printf 'ERROR: failed experiments: %s\n' "${FAILED_EXPS[*]}" >&2
	exit 1
fi
printf 'ALL PASS: %s\n' "$*"
