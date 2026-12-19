#!/usr/bin/env bash
# Lightweight smoke tests for the lambda10 checkout and storage layout.
# This script never runs microbench.py, disk IO benchmarks, or load tests.
set -euo pipefail
umask 077

usage() {
	cat <<'USAGE'
Usage: smoke_lambda10.sh [--help]

Environment overrides:
  MANSIO_SHARED_ROOT  NFSv4 shared root (default: $HOME/ml_lab/mansio-v1)
  MANSIO_LOCAL_ACTIVE Local ext4 active-state dir (default: /var/tmp/$USER/mansio-v1/active)
  MANSIO_PYTHON       Python 3.11+ with pytest
                      (default: $HOME/ml_lab/envs/pyco/bin/python3.12)
  MANSIO_CHECKOUT_DIR Main checkout (default: $MANSIO_SHARED_ROOT/checkouts/mansio-v1)
  MANSIO_PR594_DIR    PR #594 checkout (default: .../checkouts/v1-minimal-core)
  MANSIO_PR595_DIR    PR #595 checkout (default: .../checkouts/v1-artifact-reduction)
USAGE
}

case "${1:-}" in
-h | --help)
	usage
	exit 0
	;;
"")
	;;
*)
	printf 'ERROR: unknown argument: %s\n' "$1" >&2
	usage >&2
	exit 2
	;;
esac
if [ "$#" -gt 1 ]; then
	printf 'ERROR: unexpected arguments\n' >&2
	usage >&2
	exit 2
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SHARED_ROOT="${MANSIO_SHARED_ROOT:-$HOME/ml_lab/mansio-v1}"
LOCAL_ACTIVE="${MANSIO_LOCAL_ACTIVE:-/var/tmp/$(id -un)/mansio-v1/active}"
PYTHON_BIN="${MANSIO_PYTHON:-$HOME/ml_lab/envs/pyco/bin/python3.12}"

shared_resolved="$(readlink -m "$SHARED_ROOT")"
active_resolved="$(readlink -m "$LOCAL_ACTIVE")"
CHECKOUT_DIR="${MANSIO_CHECKOUT_DIR:-$shared_resolved/checkouts/mansio-v1}"
PR594_DIR="${MANSIO_PR594_DIR:-$shared_resolved/checkouts/v1-minimal-core}"
PR595_DIR="${MANSIO_PR595_DIR:-$shared_resolved/checkouts/v1-artifact-reduction}"
if [ ! -d "$shared_resolved/artifacts" ] || [ ! -d "$active_resolved" ]; then
	printf 'ERROR: run prepare_lambda10.sh first (missing shared artifacts or active dir)\n' >&2
	exit 1
fi
shared_fs="$(findmnt -no FSTYPE -T "$shared_resolved" 2>/dev/null || true)"
case "$shared_fs" in
nfs | nfs4)
	;;
*)
	printf 'ERROR: shared root is not NFS: %s (%s)\n' "$shared_resolved" "${shared_fs:-unknown}" >&2
	exit 1
	;;
esac
active_fs="$(findmnt -no FSTYPE -T "$active_resolved" 2>/dev/null || true)"
if [ "$active_fs" != "ext4" ]; then
	printf 'ERROR: active root is not ext4: %s (%s)\n' "$active_resolved" "${active_fs:-unknown}" >&2
	exit 1
fi
if [ ! -x "$PYTHON_BIN" ]; then
	printf 'ERROR: python executable not found: %s\n' "$PYTHON_BIN" >&2
	exit 1
fi
"$PYTHON_BIN" - <<'PY'
import sys
if sys.version_info < (3, 11):
    raise SystemExit(f"python >= 3.11 required, got {sys.version}")
import pytest  # noqa: F401
PY

BASETEMP="$(mktemp -d "$active_resolved/pytest.XXXXXX")"
cleanup() {
	rm -rf -- "$BASETEMP"
}
trap cleanup EXIT
export PYTHONDONTWRITEBYTECODE=1
export PYTHONNOUSERSITE=1

# Each checkout is entered with cd before pytest runs. A checkout with its own
# tests/conftest.py inserts its src directory at sys.path[0]; otherwise
# pyproject.toml pythonpath=["src"] applies. The checkout being tested wins.
run_pytest() {
	local label="$1"
	local dir="$2"
	shift 2
	if [ ! -d "$dir" ]; then
		printf 'ERROR: missing checkout for %s: %s\n' "$label" "$dir" >&2
		exit 1
	fi
	printf '\n== smoke: %s (%s) ==\n' "$label" "$dir"
	mkdir -p "$BASETEMP/tmp-$label"
	(
		cd "$dir"
		TMPDIR="$BASETEMP/tmp-$label" "$PYTHON_BIN" -B -m pytest \
			-p no:asyncio -p no:cacheprovider -o addopts="" -q \
			--basetemp="$BASETEMP/$label" "$@"
	)
}

run_pytest pr594 "$PR594_DIR" tests/test_mailbox.py
run_pytest pr595 "$PR595_DIR" \
	tests/test_artifact_contract.py \
	tests/test_artifact_lifecycle.py \
	tests/test_db_schema.py \
	tests/test_local_cas.py
research_test="$CHECKOUT_DIR/research/auth-diagnosis/tests/test_auth_diagnosis.py"
if [ -f "$research_test" ]; then
	run_pytest research-auth "$CHECKOUT_DIR" "$research_test"
else
	printf 'WARN: missing research auth test, skipping: %s\n' "$research_test" >&2
fi

printf '\n== smoke: storage layout (NFS artifacts, ext4 SQLite WAL) ==\n'
"$PYTHON_BIN" -B "$SCRIPT_DIR/storage_layout_smoke.py" \
	--shared-root "$shared_resolved" \
	--active-root "$active_resolved" \
	--pr594-src "$PR594_DIR/src" \
	--pr595-src "$PR595_DIR/src"

printf '\nsmoke_lambda10: PASS\n'
