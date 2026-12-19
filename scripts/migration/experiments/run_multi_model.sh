#!/usr/bin/env bash
# Bounded R6 multi-model experiment runner for Mansio v1 on lambda10.
# Verifies model IDs through the models API, runs sequential rate-limited
# model calls, keeps live SQLite only under node-local ext4, and writes
# durable results/manifests/logs to NFS.
set -euo pipefail
umask 077

usage() {
	cat <<'USAGE'
Usage: run_multi_model.sh [--help]

Environment overrides:
  MANSIO_SHARED_ROOT   NFS shared root (default: $HOME/ml_lab/mansio-v1)
  MANSIO_LOCAL_ACTIVE  Local ext4 active root (default: /var/tmp/$USER/mansio-v1/active)
  MANSIO_PYTHON        Python 3.11+ (default: $HOME/ml_lab/envs/pyco/bin/python3.12)
  MANSIO_MAILBOX_SRC   PR #594 src dir (default: $MANSIO_SHARED_ROOT/checkouts/v1-minimal-core/src)
  MANSIO_CPU_AFFINITY  taskset CPU list (default: 0)
  MANSIO_NICE          nice level (default: 19)
  MANSIO_RUN_LABEL     Optional suffix for result/manifest/log names
  MANSIO_R6_REQUESTED_MODELS  comma list (default: inkling-2-small,muse-spark-open,ergo,nemohonk-flash,nemohonk-nano)
  MANSIO_R6_MODEL_ALIASES     comma list of explicit requested=actual aliases (default: empty)
  MANSIO_R6_SCALES            comma list of task counts (default: 4,8)
  MANSIO_R6_WORKER_SLOTS      worker slots per trial (default: 2)
  MANSIO_R6_TASK_SEED         deterministic task seed (default: 20261219)
  MANSIO_R6_MODEL_SEED        model request seed (default: 20261219)
  MANSIO_R6_MAX_TOKENS        max output tokens per call (default: 1024)
  MANSIO_R6_MAX_PROMPT_CHARS  context prompt char budget (default: 4000)
  MANSIO_R6_MAX_RETRIES       retries per model call (default: 1)
  MANSIO_R6_MODEL_TIMEOUT_S   per-call timeout seconds (default: 30)
  MANSIO_R6_MAX_RPM           max requests per minute (default: 60)
  MANSIO_R6_MAX_TPM           max tokens per minute (default: 30000)
  MANSIO_R6_MAX_TOTAL_CALLS   run call cap (default: 320)
  MANSIO_R6_MAX_TOTAL_TOKENS  run token cap (default: 250000)
  MANSIO_R6_TOTAL_BUDGET_S    total wall budget seconds (default: 900)
  MANSIO_R6_MAX_LOAD1         other-user runnable-tasks stop threshold (default: 4.0)
  MANSIO_R6_MIN_AVAIL_MB      available-memory stop threshold (default: 32768)
  MANSIO_R6_API_BASE          Rosetta API base (default: https://rosetta.service.oaklight.top)
  MANSIO_R6_CONNECT_TO        optional TLS tunnel HOST:PORT:DEST_HOST:DEST_PORT
  MANSIO_R6_API_KEY_ENV       API key env var name (default: MANSIO_ROSETTA_API_KEY)
  MANSIO_R6_LIMIT_CONFIGS     optional config count limit for smoke runs (default: 0 = all)
  MANSIO_R6_CONFIG_FILTER     optional substring filter for smoke runs (default: all)
  MANSIO_R6_SKIP_AVAIL_PROBES set 1 to skip tiny availability probes (default: 0)

The API key must be present in the named environment variable and is never
written to results, manifests, logs, or repository files.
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
	"$SELF_DIR/model_http.py"
	"$SELF_DIR/scaling_runtime.py"
	"$SELF_DIR/r6_multi_model.py"
	"$SELF_DIR/run_multi_model.sh"
)
SHARED_ROOT="${MANSIO_SHARED_ROOT:-$HOME/ml_lab/mansio-v1}"
LOCAL_ACTIVE="${MANSIO_LOCAL_ACTIVE:-/var/tmp/$(id -un)/mansio-v1/active}"
shared_resolved="$(readlink -m "$SHARED_ROOT")"
active_resolved="$(readlink -m "$LOCAL_ACTIVE")"
PYTHON_BIN="${MANSIO_PYTHON:-$HOME/ml_lab/envs/pyco/bin/python3.12}"
MAILBOX_SRC="${MANSIO_MAILBOX_SRC:-$shared_resolved/checkouts/v1-minimal-core/src}"
CPU_AFFINITY="${MANSIO_CPU_AFFINITY:-0}"
NICE_LEVEL="${MANSIO_NICE:-19}"
RUN_LABEL="${MANSIO_RUN_LABEL:-}"
R6_REQUESTED_MODELS="${MANSIO_R6_REQUESTED_MODELS:-inkling-2-small,muse-spark-open,ergo,nemohonk-flash,nemohonk-nano}"
R6_MODEL_ALIASES="${MANSIO_R6_MODEL_ALIASES:-}"
R6_SCALES="${MANSIO_R6_SCALES:-4,8}"
R6_WORKER_SLOTS="${MANSIO_R6_WORKER_SLOTS:-2}"
R6_TASK_SEED="${MANSIO_R6_TASK_SEED:-20261219}"
R6_MODEL_SEED="${MANSIO_R6_MODEL_SEED:-20261219}"
R6_MAX_TOKENS="${MANSIO_R6_MAX_TOKENS:-1024}"
R6_MAX_PROMPT_CHARS="${MANSIO_R6_MAX_PROMPT_CHARS:-4000}"
R6_MAX_RETRIES="${MANSIO_R6_MAX_RETRIES:-1}"
R6_MODEL_TIMEOUT_S="${MANSIO_R6_MODEL_TIMEOUT_S:-30}"
R6_CONCURRENCY="${MANSIO_R6_CONCURRENCY:-1}"
R6_MAX_RPM="${MANSIO_R6_MAX_RPM:-60}"
R6_MAX_TPM="${MANSIO_R6_MAX_TPM:-30000}"
R6_MAX_TOTAL_CALLS="${MANSIO_R6_MAX_TOTAL_CALLS:-320}"
R6_MAX_TOTAL_TOKENS="${MANSIO_R6_MAX_TOTAL_TOKENS:-250000}"
R6_TOTAL_BUDGET_S="${MANSIO_R6_TOTAL_BUDGET_S:-900}"
R6_MAX_LOAD1="${MANSIO_R6_MAX_LOAD1:-4.0}"
R6_MIN_AVAIL_MB="${MANSIO_R6_MIN_AVAIL_MB:-32768}"
R6_API_BASE="${MANSIO_R6_API_BASE:-https://rosetta.service.oaklight.top}"
R6_CONNECT_TO="${MANSIO_R6_CONNECT_TO:-}"
R6_API_KEY_ENV="${MANSIO_R6_API_KEY_ENV:-MANSIO_ROSETTA_API_KEY}"
R6_LIMIT_CONFIGS="${MANSIO_R6_LIMIT_CONFIGS:-0}"
R6_CONFIG_FILTER="${MANSIO_R6_CONFIG_FILTER:-}"
R6_SKIP_AVAIL_PROBES="${MANSIO_R6_SKIP_AVAIL_PROBES:-0}"
LABEL_SUFFIX="${RUN_LABEL:+-$RUN_LABEL}"
API_KEY_VALUE="${!R6_API_KEY_ENV:-}"

if [ -z "$API_KEY_VALUE" ]; then
	printf 'ERROR: missing API key environment variable %s\n' "$R6_API_KEY_ENV" >&2
	exit 1
fi
unset API_KEY_VALUE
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
if [ ! -x "$PYTHON_BIN" ] || [ ! -f "$MAILBOX_SRC/mansio_v1/mailbox.py" ]; then
	printf 'ERROR: required python or mailbox source missing\n' >&2
	exit 1
fi

RESULTS_DIR="$shared_resolved/results/lambda10-v1"
LOGS_DIR="$shared_resolved/logs/lambda10-v1"
mkdir -p "$RESULTS_DIR" "$LOGS_DIR"
chmod 700 "$RESULTS_DIR" "$LOGS_DIR"
LOG_PATH="$LOGS_DIR/r6${LABEL_SUFFIX}-$(date -u +%Y%m%dT%H%M%SZ).log"
OUT_JSON="$RESULTS_DIR/r6${LABEL_SUFFIX}.json"

quote_shell() {
	printf '%q' "$1"
}

ALIAS_ARGS=()
ALIAS_DISPLAY=""
if [ -n "$R6_MODEL_ALIASES" ]; then
	IFS=',' read -ra ALIAS_PAIRS <<<"$R6_MODEL_ALIASES"
	for pair in "${ALIAS_PAIRS[@]}"; do
		pair="$(printf '%s' "$pair" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')"
		if [ -n "$pair" ]; then
			ALIAS_ARGS+=(--model-alias "$pair")
			ALIAS_DISPLAY+=" --model-alias $(quote_shell "$pair")"
		fi
	done
fi

SKIP_PROBE_ARGS=()
if [ "$R6_SKIP_AVAIL_PROBES" = "1" ]; then
	SKIP_PROBE_ARGS+=(--skip-availability-probes)
fi

CMD="$(quote_shell "$PYTHON_BIN") -B $(quote_shell "$SELF_DIR/r6_multi_model.py") --active-root $(quote_shell "$active_resolved") --shared-root $(quote_shell "$shared_resolved") --mailbox-src $(quote_shell "$MAILBOX_SRC") --out $(quote_shell "$OUT_JSON") --label $(quote_shell "$RUN_LABEL") --api-base $(quote_shell "$R6_API_BASE") --connect-to $(quote_shell "$R6_CONNECT_TO") --api-key-env $(quote_shell "$R6_API_KEY_ENV") --requested-models $(quote_shell "$R6_REQUESTED_MODELS")$ALIAS_DISPLAY --scales $(quote_shell "$R6_SCALES") --worker-slots $(quote_shell "$R6_WORKER_SLOTS") --task-seed $(quote_shell "$R6_TASK_SEED") --model-seed $(quote_shell "$R6_MODEL_SEED") --max-tokens $(quote_shell "$R6_MAX_TOKENS") --max-prompt-chars $(quote_shell "$R6_MAX_PROMPT_CHARS") --max-retries $(quote_shell "$R6_MAX_RETRIES") --model-timeout-s $(quote_shell "$R6_MODEL_TIMEOUT_S") --concurrency $(quote_shell "$R6_CONCURRENCY") --max-requests-per-minute $(quote_shell "$R6_MAX_RPM") --max-tokens-per-minute $(quote_shell "$R6_MAX_TPM") --max-total-calls $(quote_shell "$R6_MAX_TOTAL_CALLS") --max-total-tokens $(quote_shell "$R6_MAX_TOTAL_TOKENS") --total-budget-s $(quote_shell "$R6_TOTAL_BUDGET_S") --max-load1 $(quote_shell "$R6_MAX_LOAD1") --min-avail-mb $(quote_shell "$R6_MIN_AVAIL_MB") --limit-configs $(quote_shell "$R6_LIMIT_CONFIGS") --config-filter $(quote_shell "$R6_CONFIG_FILTER")"

export MANSIO_PYTHON="$PYTHON_BIN" MANSIO_SHARED_ROOT="$shared_resolved" \
	MANSIO_LOCAL_ACTIVE="$active_resolved" MANSIO_MAILBOX_SRC="$MAILBOX_SRC" \
	MANSIO_EXPERIMENT_DIR="$SELF_DIR" MANSIO_RUN_LABEL="$RUN_LABEL" \
	MANSIO_R6_MANIFEST_COMMAND="$CMD" MANSIO_R6_REQUESTED_MODELS="$R6_REQUESTED_MODELS" \
	MANSIO_R6_MODEL_ALIASES="$R6_MODEL_ALIASES" MANSIO_R6_SCALES="$R6_SCALES" \
	MANSIO_R6_WORKER_SLOTS="$R6_WORKER_SLOTS" MANSIO_R6_TASK_SEED="$R6_TASK_SEED" \
	MANSIO_R6_MODEL_SEED="$R6_MODEL_SEED" MANSIO_R6_MAX_TOKENS="$R6_MAX_TOKENS" \
	MANSIO_R6_MAX_PROMPT_CHARS="$R6_MAX_PROMPT_CHARS" MANSIO_R6_MAX_RETRIES="$R6_MAX_RETRIES" \
	MANSIO_R6_MODEL_TIMEOUT_S="$R6_MODEL_TIMEOUT_S" MANSIO_R6_CONCURRENCY="$R6_CONCURRENCY" \
	MANSIO_R6_MAX_RPM="$R6_MAX_RPM" MANSIO_R6_MAX_TPM="$R6_MAX_TPM" \
	MANSIO_R6_MAX_TOTAL_CALLS="$R6_MAX_TOTAL_CALLS" MANSIO_R6_MAX_TOTAL_TOKENS="$R6_MAX_TOTAL_TOKENS" \
	MANSIO_R6_TOTAL_BUDGET_S="$R6_TOTAL_BUDGET_S" MANSIO_R6_MAX_LOAD1="$R6_MAX_LOAD1" \
	MANSIO_R6_MIN_AVAIL_MB="$R6_MIN_AVAIL_MB" MANSIO_R6_API_BASE="$R6_API_BASE" \
	MANSIO_R6_CONNECT_TO="$R6_CONNECT_TO" MANSIO_R6_API_KEY_ENV="$R6_API_KEY_ENV" \
	MANSIO_R6_LIMIT_CONFIGS="$R6_LIMIT_CONFIGS" MANSIO_R6_CONFIG_FILTER="$R6_CONFIG_FILTER" \
	MANSIO_R6_SKIP_AVAIL_PROBES="$R6_SKIP_AVAIL_PROBES" \
	MANSIO_CPU_AFFINITY="$CPU_AFFINITY" MANSIO_NICE="$NICE_LEVEL"

# Manifest with provenance and safety parameters (never includes the API key).
MANSIO_MANIFEST_SCRIPTS="${SCRIPT_FILES[*]}" "$PYTHON_BIN" -B - "$OUT_JSON" <<'PY'
import hashlib, json, os, platform, socket, subprocess, sys, time
from pathlib import Path

(out_path,) = sys.argv[1:]
out_json = Path(out_path)
results_dir = out_json.parent
exp = "r6"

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
        return subprocess.check_output(
            ["git", "-C", path, *args], text=True, timeout=10
        ).strip()
    except Exception:
        return "unknown"

def py_version(py):
    try:
        out = subprocess.check_output(
            [py, "-c", "import sys,sqlite3; print(sys.version.split()[0], sqlite3.sqlite_version)"],
            text=True,
            timeout=10,
        ).strip()
        return out.split()
    except Exception:
        return ["unknown", "unknown"]

def fs(path):
    try:
        return subprocess.check_output(
            ["findmnt", "-no", "FSTYPE,SOURCE", "-T", path], text=True, timeout=10
        ).strip()
    except Exception:
        return "unknown"

py = os.environ.get("MANSIO_PYTHON", os.path.expanduser("~/ml_lab/envs/pyco/bin/python3.12"))
shared = os.environ.get("MANSIO_SHARED_ROOT", os.path.expanduser("~/ml_lab/mansio-v1"))
active = os.environ.get("MANSIO_LOCAL_ACTIVE", f"/var/tmp/{os.environ.get('USER','pding')}/mansio-v1/active")
mbox_src = os.environ.get("MANSIO_MAILBOX_SRC", f"{shared}/checkouts/v1-minimal-core/src")
pver, pysqlite = py_version(py)
label = os.environ.get("MANSIO_RUN_LABEL", "")
suffix = f"-{label}" if label else ""
manifest = {
    "experiment": exp,
    "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    "host": socket.gethostname(),
    "platform": platform.platform(),
    "kernel": platform.release(),
    "python": pver,
    "python_bin": py,
    "sqlite": pysqlite,
    "label": label,
    "command": os.environ.get("MANSIO_R6_MANIFEST_COMMAND", "r6_multi_model.py"),
    "source_script": str(Path(os.environ.get("MANSIO_EXPERIMENT_DIR", ".")) / "r6_multi_model.py"),
    "source_commits": {
        "mansio_checkout_shared": git(f"{shared}/checkouts/mansio-v1", "rev-parse", "--short=12", "HEAD"),
        "pr594_minimal_core_src": git(mbox_src, "rev-parse", "--short=12", "HEAD"),
        "experiment_script_dir": git(os.environ.get("MANSIO_EXPERIMENT_DIR", "."), "rev-parse", "--short=12", "HEAD"),
    },
    "paths": {
        "shared_root": shared,
        "shared_fs": fs(shared),
        "active_root": active,
        "active_fs": fs(active),
        "mailbox_src": mbox_src,
        "results_dir": os.path.realpath(results_dir),
        "result_json": os.path.realpath(out_json),
    },
    "parameters": {
        "requested_models": os.environ.get("MANSIO_R6_REQUESTED_MODELS", ""),
        "model_aliases": os.environ.get("MANSIO_R6_MODEL_ALIASES", ""),
        "scales": os.environ.get("MANSIO_R6_SCALES", "4,8"),
        "worker_slots": os.environ.get("MANSIO_R6_WORKER_SLOTS", "2"),
        "task_seed": os.environ.get("MANSIO_R6_TASK_SEED", "20261219"),
        "model_seed": os.environ.get("MANSIO_R6_MODEL_SEED", "20261219"),
        "max_tokens": os.environ.get("MANSIO_R6_MAX_TOKENS", "1024"),
        "max_prompt_chars": os.environ.get("MANSIO_R6_MAX_PROMPT_CHARS", "4000"),
        "max_retries": os.environ.get("MANSIO_R6_MAX_RETRIES", "1"),
        "model_timeout_s": os.environ.get("MANSIO_R6_MODEL_TIMEOUT_S", "30"),
        "concurrency_requests": os.environ.get("MANSIO_R6_CONCURRENCY", "1"),
        "max_requests_per_minute": os.environ.get("MANSIO_R6_MAX_RPM", "60"),
        "max_tokens_per_minute": os.environ.get("MANSIO_R6_MAX_TPM", "30000"),
        "max_total_calls": os.environ.get("MANSIO_R6_MAX_TOTAL_CALLS", "320"),
        "max_total_tokens": os.environ.get("MANSIO_R6_MAX_TOTAL_TOKENS", "250000"),
        "total_budget_s": os.environ.get("MANSIO_R6_TOTAL_BUDGET_S", "900"),
        "max_load1": os.environ.get("MANSIO_R6_MAX_LOAD1", "4.0"),
        "min_avail_mb": os.environ.get("MANSIO_R6_MIN_AVAIL_MB", "32768"),
        "api_base": os.environ.get("MANSIO_R6_API_BASE", "https://rosetta.service.oaklight.top"),
        "connect_to": os.environ.get("MANSIO_R6_CONNECT_TO", ""),
        "limit_configs": os.environ.get("MANSIO_R6_LIMIT_CONFIGS", "0"),
        "config_filter": os.environ.get("MANSIO_R6_CONFIG_FILTER", ""),
        "skip_availability_probes": os.environ.get("MANSIO_R6_SKIP_AVAIL_PROBES", "0"),
    },
    "user_authorization": {
        "basis": (
            "user requested controlled multi-model R6 experiments (muse-spark-open, "
            "ergo, nemohonk-flash, nemohonk-nano alongside inkling-2-small) with "
            "explicit rate limits and site policy; earlier user message confirmed "
            "lambda10 + inkling-2-small for Mansio research within actual site "
            "policy and bounded resource safety"
        ),
        "scope": (
            "user-level approval only; not a site-owner ticket, quota "
            "confirmation, or local policy file"
        ),
        "models_requested": os.environ.get("MANSIO_R6_REQUESTED_MODELS", ""),
    },
    "model": {
        "api_key_env": os.environ.get("MANSIO_R6_API_KEY_ENV", "MANSIO_ROSETTA_API_KEY"),
        "api_key_recorded": False,
        "api_key_present": bool(os.environ.get(os.environ.get("MANSIO_R6_API_KEY_ENV", "MANSIO_ROSETTA_API_KEY"))),
        "cost_status": "unavailable",
        "cost_note": "Rosetta /v1/models metadata exposes no pricing fields",
    },
    "script_sha256": {
        Path(p).name: sha256_file(p)
        for p in os.environ.get("MANSIO_MANIFEST_SCRIPTS", "").split()
        if p and os.path.isfile(p)
    },
    "worktree_dirty": {
        "experiment_script_dir": dirty_tree(os.environ.get("MANSIO_EXPERIMENT_DIR", ".")),
        "pr594_minimal_core_src": dirty_tree(mbox_src),
    },
    "resource_limits": {
        "cpu_affinity": os.environ.get("MANSIO_CPU_AFFINITY", "0"),
        "nice": os.environ.get("MANSIO_NICE", "19"),
        "ulimit_cpu_seconds": 120,
        "ulimit_virtual_memory_kib": 2097152,
        "ulimit_open_files": 256,
        "ulimit_file_size_kib": 65536,
        "concurrency_requests": 1,
        "max_requests_per_minute": float(os.environ.get("MANSIO_R6_MAX_RPM", "60")),
        "max_tokens_per_minute": float(os.environ.get("MANSIO_R6_MAX_TPM", "30000")),
        "max_total_calls": int(os.environ.get("MANSIO_R6_MAX_TOTAL_CALLS", "320")),
        "max_total_tokens": int(os.environ.get("MANSIO_R6_MAX_TOTAL_TOKENS", "250000")),
        "total_budget_s": float(os.environ.get("MANSIO_R6_TOTAL_BUDGET_S", "900")),
        "sustained_load_benchmarks": False,
    },
    "safety": {
        "site_policy_confirmed": False,
        "site_policy_checked": True,
        "site_policy_sources": [
            "https://help.cels.anl.gov/docs/getting-started-with-cels-computing/computing-resources/",
            "https://help.cels.anl.gov/docs/linux/login-compute-and-home-nodes/",
            "https://help.cels.anl.gov/2026/05/13/planned-outage-cels-systems-it-services-240-data-center-may-18-19-2026/",
        ],
        "host_classification": "CELS managed compute environment (LAMBDA); compute nodes permit CPU jobs",
        "site_owner_specific_approval": "unconfirmed",
        "bounded_fixed_work_only": True,
        "contention_stop_metric": "other_user_runnable_tasks",
        "live_sqlite_on_nfs": False,
        "load_or_stress_benchmarks_run": False,
    },
}
path = results_dir / f"manifest-{exp}{suffix}.json"
tmp = path.with_name(path.name + ".tmp")
tmp.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
os.replace(tmp, path)
print(f"MANIFEST R6 -> {path}")
PY

run_limited() {
	local log_path="$1"
	shift
	(
		export PYTHONDONTWRITEBYTECODE=1
		export PYTHONNOUSERSITE=1
		export TMPDIR="$active_resolved"
		taskset -c "$CPU_AFFINITY" nice -n "$NICE_LEVEL" bash -c \
			'ulimit -t 120; ulimit -v 2097152; ulimit -n 256; ulimit -f 65536; exec "$@"' _ \
			"$@" >"$log_path" 2>&1
	)
}

printf '\n== R6 multi-model (%s) ==\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
rc=0
run_limited "$LOG_PATH" "$PYTHON_BIN" -B "$SELF_DIR/r6_multi_model.py" \
	--active-root "$active_resolved" --shared-root "$shared_resolved" \
	--mailbox-src "$MAILBOX_SRC" --out "$OUT_JSON" --label "$RUN_LABEL" \
	--api-base "$R6_API_BASE" --connect-to "$R6_CONNECT_TO" \
	--api-key-env "$R6_API_KEY_ENV" --requested-models "$R6_REQUESTED_MODELS" \
	"${ALIAS_ARGS[@]}" --scales "$R6_SCALES" --worker-slots "$R6_WORKER_SLOTS" \
	--task-seed "$R6_TASK_SEED" --model-seed "$R6_MODEL_SEED" \
	--max-tokens "$R6_MAX_TOKENS" --max-prompt-chars "$R6_MAX_PROMPT_CHARS" \
	--max-retries "$R6_MAX_RETRIES" --model-timeout-s "$R6_MODEL_TIMEOUT_S" \
	--concurrency "$R6_CONCURRENCY" \
	--max-requests-per-minute "$R6_MAX_RPM" --max-tokens-per-minute "$R6_MAX_TPM" \
	--max-total-calls "$R6_MAX_TOTAL_CALLS" --max-total-tokens "$R6_MAX_TOTAL_TOKENS" \
	--total-budget-s "$R6_TOTAL_BUDGET_S" --max-load1 "$R6_MAX_LOAD1" \
	--min-avail-mb "$R6_MIN_AVAIL_MB" --limit-configs "$R6_LIMIT_CONFIGS" --config-filter "$R6_CONFIG_FILTER" \
	"${SKIP_PROBE_ARGS[@]}" || rc=$?
if [ "$rc" -ne 0 ]; then
	printf 'FAILED R6 rc=%s log=%s\n' "$rc" "$LOG_PATH" >&2
	exit 1
fi
printf 'log=%s\nALL PASS: R6\n' "$LOG_PATH"
