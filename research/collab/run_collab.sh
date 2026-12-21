#!/usr/bin/env bash
# Bounded dependent multi-agent collaboration experiment runner (lambda10).
# Fail-closed layout checks: shared root NFS for durable results/logs;
# node-local ext4 active root for every live SQLite database and temp file.
set -euo pipefail
umask 077

usage() {
	cat <<'USAGE'
Usage: run_collab.sh [all|core|models|fault521|crash|stale] ...

Environment overrides (defaults in parentheses):
  MANSIO_SHARED_ROOT       NFS root ($HOME/ml_lab/mansio-v1)
  MANSIO_LOCAL_ACTIVE      ext4 active root (/var/tmp/$USER/mansio-v1/active)
  MANSIO_PYTHON            Python 3.11+ ($HOME/ml_lab/envs/pyco/bin/python3.12)
  MANSIO_COLLAB_MAILBOX_SRC  source tree with mansio_v1/mailbox.py (<repo>/src)
  MANSIO_ROSETTA_API_KEY   API key env (must be set unless key file given)
  MANSIO_COLLAB_API_KEY_FILE  optional key file path (never recorded)
  MANSIO_COLLAB_SEEDS      comma seeds (20261219,20261220)
  MANSIO_COLLAB_PROTOCOLS  (mansio_v1,sqlite_polling)
  MANSIO_COLLAB_CRASH_PROTOCOLS (mansio_v1,sqlite_polling,sqlite_polling_naive)
  MANSIO_COLLAB_AGENT_COUNTS (2,4,8,16)
  MANSIO_COLLAB_MODELS_AGENTS (4)
  MANSIO_COLLAB_MAX_TOKENS (1024)
  MANSIO_COLLAB_MAX_MODEL_ATTEMPTS (4)
  MANSIO_COLLAB_MAX_RETRY_AFTER_S (25)
  MANSIO_COLLAB_CALL_TIMEOUT_S (30)
  MANSIO_COLLAB_SUITE_BUDGET_S (900)
  MANSIO_COLLAB_TRIAL_TIMEOUT_S (120)
  MANSIO_COLLAB_CRASH_TIMEOUT_S (25)
  MANSIO_COLLAB_CRASH_LEASE_MS (6000)
  MANSIO_COLLAB_RESULTS_DIR, MANSIO_COLLAB_LOGS_DIR
USAGE
}

case "${1:-}" in -h|--help) usage; exit 0 ;; esac

SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SELF_DIR/../.." && pwd)"
SHARED_ROOT="${MANSIO_SHARED_ROOT:-$HOME/ml_lab/mansio-v1}"
LOCAL_ACTIVE="${MANSIO_LOCAL_ACTIVE:-/var/tmp/$(id -un)/mansio-v1/active}"
PYTHON_BIN="${MANSIO_PYTHON:-$HOME/ml_lab/envs/pyco/bin/python3.12}"
MAILBOX_SRC="${MANSIO_COLLAB_MAILBOX_SRC:-$REPO_ROOT/src}"
RESULTS_DIR="${MANSIO_COLLAB_RESULTS_DIR:-$SHARED_ROOT/results/collab-v1}"
LOGS_DIR="${MANSIO_COLLAB_LOGS_DIR:-$SHARED_ROOT/logs/collab-v1}"
SEEDS="${MANSIO_COLLAB_SEEDS:-20261219,20261220}"
PROTOCOLS="${MANSIO_COLLAB_PROTOCOLS:-mansio_v1,sqlite_polling}"
CRASH_PROTOCOLS="${MANSIO_COLLAB_CRASH_PROTOCOLS:-mansio_v1,sqlite_polling,sqlite_polling_naive}"
STALE_PROTOCOLS="${MANSIO_COLLAB_STALE_PROTOCOLS:-mansio_v1,sqlite_polling,sqlite_polling_naive}"
AGENT_COUNTS="${MANSIO_COLLAB_AGENT_COUNTS:-2,4,8,16}"
MODELS_AGENTS="${MANSIO_COLLAB_MODELS_AGENTS:-4}"
FAULT_AGENTS="${MANSIO_COLLAB_FAULT_AGENTS:-4}"
CRASH_AGENTS="${MANSIO_COLLAB_CRASH_AGENTS:-4}"
MAX_TOKENS="${MANSIO_COLLAB_MAX_TOKENS:-1024}"
TEMPERATURE="${MANSIO_COLLAB_TEMPERATURE:-0.0}"
REASONING_EFFORT="${MANSIO_COLLAB_REASONING_EFFORT:-low}"
CALL_TIMEOUT_S="${MANSIO_COLLAB_CALL_TIMEOUT_S:-30}"
MAX_MODEL_ATTEMPTS="${MANSIO_COLLAB_MAX_MODEL_ATTEMPTS:-4}"
RETRY_BACKOFF_S="${MANSIO_COLLAB_RETRY_BACKOFF_S:-1.0}"
MAX_RETRY_AFTER_S="${MANSIO_COLLAB_MAX_RETRY_AFTER_S:-25}"
GLOBAL_CONCURRENCY="${MANSIO_COLLAB_GLOBAL_CONCURRENCY:-4}"
PER_MODEL_CONCURRENCY="${MANSIO_COLLAB_PER_MODEL_CONCURRENCY:-2}"
MIN_START_INTERVAL_S="${MANSIO_COLLAB_MIN_START_INTERVAL_S:-0.05}"
MAX_RPM="${MANSIO_COLLAB_MAX_RPM:-60}"
MAX_TPM="${MANSIO_COLLAB_MAX_TPM:-30000}"
TRIAL_TIMEOUT_S="${MANSIO_COLLAB_TRIAL_TIMEOUT_S:-120}"
SUITE_BUDGET_S="${MANSIO_COLLAB_SUITE_BUDGET_S:-900}"
CRASH_TIMEOUT_S="${MANSIO_COLLAB_CRASH_TIMEOUT_S:-25}"
CRASH_LEASE_MS="${MANSIO_COLLAB_CRASH_LEASE_MS:-6000}"
LEASE_MS="${MANSIO_COLLAB_LEASE_MS:-120000}"
STALE_LEASE_MS="${MANSIO_COLLAB_STALE_LEASE_MS:-150}"
MAX_LOAD1="${MANSIO_COLLAB_MAX_LOAD1:-4.0}"
MIN_AVAIL_MB="${MANSIO_COLLAB_MIN_AVAIL_MB:-32768}"
RANDOMIZATION_SEED="${MANSIO_COLLAB_RANDOMIZATION_SEED:-20261219}"
RUN_LABEL="${MANSIO_COLLAB_RUN_LABEL:-}"

shared_resolved="$(readlink -m "$SHARED_ROOT")"
active_resolved="$(readlink -m "$LOCAL_ACTIVE")"
env_shared_fs="$(findmnt -no FSTYPE -T "$shared_resolved" 2>/dev/null || true)"
case "$env_shared_fs" in
nfs|nfs4) ;;
*) printf 'ERROR: shared root %s is not NFS (%s)\n' "$shared_resolved" "${env_shared_fs:-unknown}" >&2; exit 1 ;;
esac
env_active_fs="$(findmnt -no FSTYPE -T "$active_resolved" 2>/dev/null || true)"
if [ "$env_active_fs" != "ext4" ]; then
	printf 'ERROR: active root %s is not ext4 (%s)\n' "$active_resolved" "${env_active_fs:-unknown}" >&2
	exit 1
fi
for path in "$PYTHON_BIN" "$MAILBOX_SRC/mansio_v1/mailbox.py" "$SELF_DIR/collab_harness.py"; do
	if [ ! -e "$path" ]; then printf 'ERROR: required path missing: %s\n' "$path" >&2; exit 1; fi
done
mkdir -p "$RESULTS_DIR" "$LOGS_DIR" "$active_resolved"
chmod 700 "$RESULTS_DIR" "$LOGS_DIR" "$active_resolved"

if [ "$#" -eq 0 ]; then set -- all; fi
SUITES=()
for item in "$@"; do
	case "$item" in
	all) SUITES+=(core models fault521 crash stale) ;;
	core|models|fault521|crash|stale) SUITES+=("$item") ;;
	*) printf 'ERROR: unknown suite %s\n' "$item" >&2; exit 2 ;;
	esac
done
NEEDS_KEY=0
for s in "${SUITES[@]}"; do [ "$s" != "stale" ] && NEEDS_KEY=1; done
if [ "$NEEDS_KEY" -eq 1 ]; then
	if [ -n "${MANSIO_COLLAB_API_KEY_FILE:-}" ]; then
		if [ ! -s "$MANSIO_COLLAB_API_KEY_FILE" ]; then printf 'ERROR: key file missing or empty\n' >&2; exit 1; fi
	else
		if [ -z "${MANSIO_ROSETTA_API_KEY:-}" ]; then printf 'ERROR: missing API key env or file\n' >&2; exit 1; fi
	fi
fi

KEY_ARGS=()
if [ -n "${MANSIO_COLLAB_API_KEY_FILE:-}" ]; then
	KEY_ARGS+=(--api-key-file "$MANSIO_COLLAB_API_KEY_FILE")
fi

run_limited() {
	local log_path="$1"; shift
	(
		export PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1 TMPDIR="$active_resolved"
		export MANSIO_PYTHON="$PYTHON_BIN" MANSIO_SHARED_ROOT="$shared_resolved" \
			MANSIO_LOCAL_ACTIVE="$active_resolved" MANSIO_COLLAB_SRC="$SELF_DIR" \
			MANSIO_COLLAB_MAILBOX_SRC="$MAILBOX_SRC" MANSIO_COLLAB_API_KEY_RECORDED=0
		taskset -c 0 nice -n 19 bash -c \
			'ulimit -t 300; ulimit -v 2097152; ulimit -n 256; ulimit -f 65536; exec "$@"' _ "$@" >"$log_path" 2>&1
	)
}

write_manifest() {
	local suite="$1" cmd="$2" started="$3" finished="$4" rc="$5" log_path="$6"
	MANSIO_COLLAB_SRC="$SELF_DIR" MANSIO_SHARED_ROOT="$shared_resolved" \
	MANSIO_LOCAL_ACTIVE="$active_resolved" MANSIO_COLLAB_MAILBOX_SRC="$MAILBOX_SRC" \
	MANSIO_COLLAB_RESULTS_DIR="$RESULTS_DIR" MANSIO_COLLAB_RUN_LABEL="$RUN_LABEL" \
	MANSIO_PARAM_SEEDS="$SEEDS" MANSIO_PARAM_PROTOCOLS="$CUR_PROTOCOLS" \
	MANSIO_PARAM_AGENT_COUNTS="$AGENT_COUNTS" MANSIO_PARAM_AGENT_COUNT="$CUR_AGENTS" \
	MANSIO_PARAM_JOBS="$CUR_JOBS" MANSIO_PARAM_LEASE_MS="$CUR_LEASE" \
	MANSIO_PARAM_MAX_TOKENS="$MAX_TOKENS" MANSIO_PARAM_MAX_MODEL_ATTEMPTS="$MAX_MODEL_ATTEMPTS" \
	MANSIO_PARAM_MAX_RETRY_AFTER_S="$MAX_RETRY_AFTER_S" \
	MANSIO_PARAM_CALL_TIMEOUT_S="$CALL_TIMEOUT_S" MANSIO_PARAM_TRIAL_TIMEOUT_S="$TRIAL_TIMEOUT_S" \
	MANSIO_PARAM_SUITE_BUDGET_S="$SUITE_BUDGET_S" MANSIO_PARAM_CRASH_TIMEOUT_S="$CRASH_TIMEOUT_S" \
	MANSIO_PARAM_RANDOMIZATION_SEED="$RANDOMIZATION_SEED" \
	MANSIO_MANIFEST_SUITE="$suite" MANSIO_MANIFEST_CMD="$cmd" MANSIO_MANIFEST_STARTED="$started" \
	MANSIO_MANIFEST_FINISHED="$finished" MANSIO_MANIFEST_RC="$rc" MANSIO_MANIFEST_LOG="$log_path" \
	"$PYTHON_BIN" -B - <<'PY'
import hashlib, json, os, platform, subprocess, sys, time
from pathlib import Path

def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()

def git(path, *args):
    try:
        return subprocess.check_output(["git", "-C", path, *args], text=True, timeout=10, stderr=subprocess.DEVNULL).strip()
    except Exception:
        return "unknown"

suite = os.environ["MANSIO_MANIFEST_SUITE"]
src = Path(os.environ["MANSIO_COLLAB_SRC"]).resolve()
repo = src.parent.parent
shared = Path(os.environ["MANSIO_SHARED_ROOT"]).resolve()
active = Path(os.environ["MANSIO_LOCAL_ACTIVE"]).resolve()
mailbox_src = Path(os.environ["MANSIO_COLLAB_MAILBOX_SRC"]).resolve()
results = Path(os.environ.get("MANSIO_COLLAB_RESULTS_DIR", str(shared / "results" / "collab-v1")))
scripts = [
    "model_client.py", "protocols.py", "workload.py", "collab_harness.py",
    "analyze_collab.py", "run_collab.sh",
]
status = git(repo, "status", "--porcelain")
manifest = {
    "experiment": suite,
    "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    "started_at": os.environ["MANSIO_MANIFEST_STARTED"],
    "finished_at": os.environ["MANSIO_MANIFEST_FINISHED"],
    "return_code": int(os.environ["MANSIO_MANIFEST_RC"]),
    "host": platform.node(),
    "platform": platform.platform(),
    "kernel": platform.release(),
    "python_bin": os.environ.get("MANSIO_PYTHON"),
    "command": os.environ["MANSIO_MANIFEST_CMD"],
    "log": os.environ["MANSIO_MANIFEST_LOG"],
    "result_json": str(results / f"{suite}{('-'+os.environ['MANSIO_COLLAB_RUN_LABEL']) if os.environ.get('MANSIO_COLLAB_RUN_LABEL') else ''}.json"),
    "source_commits": {
        "research_collab_src": git(repo, "rev-parse", "--short=12", "HEAD"),
        "mailbox_src_repo": git(mailbox_src.parent.parent, "rev-parse", "--short=12", "HEAD"),
        "mailbox_py_sha256": sha256(mailbox_src / "mansio_v1" / "mailbox.py") if (mailbox_src / "mansio_v1" / "mailbox.py").is_file() else "missing",
    },
    "paths": {
        "shared_root": str(shared),
        "shared_fs": subprocess.check_output(["findmnt", "-no", "FSTYPE,SOURCE", "-T", str(shared)], text=True).strip(),
        "active_root": str(active),
        "active_fs": subprocess.check_output(["findmnt", "-no", "FSTYPE,SOURCE", "-T", str(active)], text=True).strip(),
        "mailbox_src": str(mailbox_src),
        "results_dir": str(results),
    },
    "script_sha256": {name: sha256(src / name) for name in scripts if (src / name).is_file()},
    "worktree_dirty": {"research_collab_src": bool(status.strip()) if status != "unknown" else None},
    "parameters": {
        "seeds": os.environ.get("MANSIO_PARAM_SEEDS", ""),
        "protocols": os.environ.get("MANSIO_PARAM_PROTOCOLS", ""),
        "agent_counts": os.environ.get("MANSIO_PARAM_AGENT_COUNTS", ""),
        "agent_count": os.environ.get("MANSIO_PARAM_AGENT_COUNT", ""),
        "jobs": os.environ.get("MANSIO_PARAM_JOBS", ""),
        "lease_ms": os.environ.get("MANSIO_PARAM_LEASE_MS", ""),
        "max_tokens": os.environ.get("MANSIO_PARAM_MAX_TOKENS", ""),
        "max_model_attempts": os.environ.get("MANSIO_PARAM_MAX_MODEL_ATTEMPTS", ""),
        "max_retry_after_s": os.environ.get("MANSIO_PARAM_MAX_RETRY_AFTER_S", ""),
        "call_timeout_s": os.environ.get("MANSIO_PARAM_CALL_TIMEOUT_S", ""),
        "trial_timeout_s": os.environ.get("MANSIO_PARAM_TRIAL_TIMEOUT_S", ""),
        "suite_budget_s": os.environ.get("MANSIO_PARAM_SUITE_BUDGET_S", ""),
        "crash_timeout_s": os.environ.get("MANSIO_PARAM_CRASH_TIMEOUT_S", ""),
        "randomization_seed": os.environ.get("MANSIO_PARAM_RANDOMIZATION_SEED", ""),
    },
    "resource_limits": {
        "cpu_affinity": "0",
        "nice": 19,
        "ulimit_cpu_seconds": 300,
        "ulimit_virtual_memory_kib": 2097152,
        "ulimit_open_files": 256,
        "ulimit_file_size_kib": 65536,
        "config_global_concurrency": os.environ.get("MANSIO_COLLAB_GLOBAL_CONCURRENCY", "4"),
        "config_per_model_concurrency": os.environ.get("MANSIO_COLLAB_PER_MODEL_CONCURRENCY", "2"),
        "config_max_rpm": os.environ.get("MANSIO_COLLAB_MAX_RPM", "60"),
        "sustained_load_benchmarks": False,
    },
    "model": {
        "api_key_env_or_file": (
            "not_required_for_stale" if suite == "stale"
            else ("key_file" if os.environ.get("MANSIO_COLLAB_API_KEY_FILE") else "MANSIO_ROSETTA_API_KEY")
        ),
        "api_key_recorded": False,
        "cost_status": "unavailable",
        "cost_note": "Rosetta /v1/models exposes no pricing fields",
    },
    "user_authorization": {
        "basis": "user requested bounded dependent multi-agent collaboration research with real Rosetta models and SQLite polling baseline",
        "scope": "user-level research authorization only; not a site-owner ticket or quota confirmation",
    },
    "safety": {
        "site_policy_checked": True,
        "site_policy_confirmed": False,
        "site_owner_specific_approval": "unconfirmed",
        "live_sqlite_on_nfs": False,
        "load_or_stress_benchmarks_run": False,
        "bounded_fixed_work_only": True,
    },
}
out = results / f"manifest-{suite}.json"
tmp = out.with_name(out.name + ".tmp")
tmp.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
os.replace(tmp, out)
print(f"MANIFEST {suite} -> {out}")
PY
}

FAILED=()
for suite in "${SUITES[@]}"; do
	suite_protocols="$PROTOCOLS"
	suite_lease="$LEASE_MS"
	suite_agents="$MODELS_AGENTS"
	case "$suite" in
	core) suite_default_jobs=6; suite_protocols="$PROTOCOLS"; suite_agents="${AGENT_COUNTS%%,*}"; suite_lease="$LEASE_MS" ;;
	models) suite_default_jobs=3; suite_protocols="mansio_v1"; suite_agents="$MODELS_AGENTS"; suite_lease="$LEASE_MS" ;;
	fault521) suite_default_jobs=2; suite_protocols="$PROTOCOLS"; suite_agents="$FAULT_AGENTS"; suite_lease="$LEASE_MS" ;;
	crash) suite_default_jobs=2; suite_protocols="$CRASH_PROTOCOLS"; suite_agents="$CRASH_AGENTS"; suite_lease="$CRASH_LEASE_MS" ;;
	stale) suite_default_jobs=1; suite_protocols="$STALE_PROTOCOLS"; suite_agents=1; suite_lease="$STALE_LEASE_MS" ;;
	esac
	suite_jobs="${MANSIO_COLLAB_JOBS:-$suite_default_jobs}"
	ts="$(date -u +%Y%m%dT%H%M%SZ)"
	log_path="$LOGS_DIR/${suite}-${ts}.log"
	out_json="$RESULTS_DIR/${suite}.json"
	args=(
		run --suite "$suite" --out "$out_json"
		--active-root "$active_resolved" --shared-root "$shared_resolved"
		--mailbox-src "$MAILBOX_SRC"
		--api-base "${MANSIO_COLLAB_API_BASE:-https://rosetta.service.oaklight.top}"
		--tunnel "${MANSIO_COLLAB_TUNNEL:-127.0.0.1:18443}"
		--api-key-env MANSIO_ROSETTA_API_KEY
		"${KEY_ARGS[@]}"
		--protocols "$suite_protocols" --seeds "$SEEDS"
		--agent-counts "$AGENT_COUNTS" --agent-count "$suite_agents"
		--jobs "$suite_jobs" --lease-ms "$suite_lease"
		--stale-lease-ms "$STALE_LEASE_MS"
		--poll-sleep-ms "${MANSIO_COLLAB_POLL_SLEEP_MS:-5}"
		--max-tokens "$MAX_TOKENS" --temperature "$TEMPERATURE"
		--reasoning-effort "$REASONING_EFFORT"
		--call-timeout-s "$CALL_TIMEOUT_S" --max-model-attempts "$MAX_MODEL_ATTEMPTS"
		--retry-backoff-s "$RETRY_BACKOFF_S"
		--max-retry-after-s "$MAX_RETRY_AFTER_S"
		--global-concurrency "$GLOBAL_CONCURRENCY"
		--per-model-concurrency "$PER_MODEL_CONCURRENCY"
		--min-start-interval-s "$MIN_START_INTERVAL_S"
		--max-rpm "$MAX_RPM" --max-tpm "$MAX_TPM"
		--trial-timeout-s "$TRIAL_TIMEOUT_S"
		--trial-max-calls "${MANSIO_COLLAB_TRIAL_MAX_CALLS:-200}"
		--trial-max-tokens "${MANSIO_COLLAB_TRIAL_MAX_TOKENS:-100000}"
		--suite-budget-s "$SUITE_BUDGET_S"
		--crash-timeout-s "$CRASH_TIMEOUT_S"
		--crash-model-concurrency "${MANSIO_COLLAB_CRASH_MODEL_CONCURRENCY:-2}"
		--max-load1 "$MAX_LOAD1" --min-avail-mb "$MIN_AVAIL_MB"
		--randomization-seed "$RANDOMIZATION_SEED"
	)
	cmd_display="$(printf '%q ' "$PYTHON_BIN" -B "$SELF_DIR/collab_harness.py" "${args[@]}")"
	CUR_PROTOCOLS="$suite_protocols"
	CUR_AGENTS="$suite_agents"
	CUR_JOBS="$suite_jobs"
	CUR_LEASE="$suite_lease"
	started="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
	printf '\n== COLLAB %s (%s) ==\n' "$suite" "$started"
	rc=0
	run_limited "$log_path" "$PYTHON_BIN" -B "$SELF_DIR/collab_harness.py" "${args[@]}" || rc=$?
	finished="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
	write_manifest "$suite" "$cmd_display" "$started" "$finished" "$rc" "$log_path"
	if [ "$rc" -ne 0 ]; then
		FAILED+=("$suite(rc=$rc)")
		printf 'FAILED %s rc=%s log=%s\n' "$suite" "$rc" "$log_path" >&2
	else
		printf 'DONE %s log=%s result=%s\n' "$suite" "$log_path" "$out_json"
	fi
done

if [ "${#FAILED[@]}" -gt 0 ]; then
	printf 'ERROR: failed suites: %s\n' "${FAILED[*]}" >&2
	exit 1
fi
printf 'ALL DONE: %s\n' "$*"
