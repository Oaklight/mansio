#!/bin/sh
# usa3_dev_run.sh — the one reviewed entry point for running the usa3 dev
# verification sequence. It reads the dev-only admin password itself
# (never on a command line, never echoed, never written to a file) and
# runs: an identity/health check, admin login, the three PR #581 smoke
# scripts, then this PR's soak_two_agent harness. Every byte of child
# output is passed through a filter that drops any line containing the
# password or a minted token (mst-/act-) before it is printed. It never
# resets the dev database; a login failure reports only the HTTP status
# and stops.
#
# Usage: ./usa3_dev_run.sh <pr581-checkout-path>
#
#   <pr581-checkout-path>  a checkout of PR #581 (agent/coordinator/usa3-dev-instance)
#                          containing docker/dev-smoke-test/{lib.sh,roundtrip.sh,
#                          dm_session.sh,presence_heartbeat.sh}.
#
# Env overrides (for local/dry-run testing only — never required on usa3):
#   MANSIO_DEV_PASSWORD_FILE   default /root/.mansio-dev/admin-password
#   MANSIO_DEV_ADMIN_URL       default http://127.0.0.1:18741
#   MANSIO_DEV_API_URL         default http://127.0.0.1:18742
#   MANSIO_DEV_CONTAINER       default mansio-dev (refuses piazza-deploy unconditionally)
#   MANSIO_USER_A, MANSIO_USER_B           default soak-agent-a / soak-agent-b
#   SOAK_ITERATIONS, SOAK_INTERVAL_SECONDS passed through to run.py

set -eu

PR581_CHECKOUT="${1:?usage: $0 <pr581-checkout-path>}"
PASSWORD_FILE="${MANSIO_DEV_PASSWORD_FILE:-/root/.mansio-dev/admin-password}"
ADMIN_URL="${MANSIO_DEV_ADMIN_URL:-http://127.0.0.1:18741}"
API_URL="${MANSIO_DEV_API_URL:-http://127.0.0.1:18742}"
CONTAINER="${MANSIO_DEV_CONTAINER:-mansio-dev}"
USER_A="${MANSIO_USER_A:-soak-agent-a}"
USER_B="${MANSIO_USER_B:-soak-agent-b}"
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)

SECRET_FOR_REDACT=""

# Drops any line containing the admin password (once known) or what looks
# like a minted token, from stdin to stdout. Never writes its input anywhere
# else.
_redact() {
	if [ -n "$SECRET_FOR_REDACT" ]; then
		grep -v -F "$SECRET_FOR_REDACT" || true
	else
		cat
	fi | grep -vE '(mst-|act-)[A-Za-z0-9]' || true
}

# Runs one child step, printing only its (redacted) output plus a single
# PASS/FAIL summary line with the exit code. Exits the whole script on
# first failure.
run_step() {
	step_name="$1"
	shift
	echo "== step: $step_name =="
	out=$(mktemp)
	rc=0
	"$@" >"$out" 2>&1 || rc=$?
	_redact <"$out"
	rm -f "$out"
	if [ "$rc" -ne 0 ]; then
		echo "FAIL: $step_name (exit $rc)"
		exit "$rc"
	fi
	echo "PASS: $step_name (exit 0)"
}

echo "== step: identity check =="
case "$CONTAINER" in
piazza-deploy)
	echo "FAIL: identity check (refusing to target piazza-deploy)"
	exit 1
	;;
esac
if ! curl -fsS "$API_URL/health" >/dev/null 2>&1; then
	echo "FAIL: identity check (health endpoint unreachable at $API_URL)"
	exit 1
fi
CONTAINER_STATUS=$(docker inspect "$CONTAINER" --format '{{.State.Status}}' 2>/dev/null || true)
if [ "$CONTAINER_STATUS" != "running" ]; then
	echo "FAIL: identity check (container '$CONTAINER' not running: '${CONTAINER_STATUS:-not found}')"
	exit 1
fi
echo "PASS: identity check (container '$CONTAINER' healthy at $API_URL)"

LIB="$PR581_CHECKOUT/docker/dev-smoke-test/lib.sh"
if [ ! -f "$LIB" ]; then
	echo "FAIL: admin login (lib.sh not found at $LIB)"
	exit 1
fi

if [ ! -r "$PASSWORD_FILE" ]; then
	echo "FAIL: admin login (password file not readable: $PASSWORD_FILE)"
	exit 1
fi
MANSIO_DEV_ADMIN_PASSWORD=$(cat "$PASSWORD_FILE")
export MANSIO_DEV_ADMIN_PASSWORD
export MANSIO_DEV_ADMIN_URL="$ADMIN_URL"
export MANSIO_DEV_API_URL="$API_URL"
SECRET_FOR_REDACT="$MANSIO_DEV_ADMIN_PASSWORD"

# shellcheck disable=SC1090
. "$LIB"

echo "== step: admin login =="
login_err=$(mktemp)
if admin_login >/dev/null 2>"$login_err"; then
	rm -f "$login_err"
	echo "PASS: admin login (exit 0)"
else
	http_status=$(grep -oE 'error: [0-9]{3}' "$login_err" | grep -oE '[0-9]{3}' | tail -n1 || true)
	rm -f "$login_err"
	echo "FAIL: admin login (HTTP ${http_status:-unknown}) — not resetting the database"
	exit 1
fi

run_step "roundtrip smoke test" "$PR581_CHECKOUT/docker/dev-smoke-test/roundtrip.sh"
run_step "dm session smoke test" "$PR581_CHECKOUT/docker/dev-smoke-test/dm_session.sh"
run_step "presence heartbeat smoke test" "$PR581_CHECKOUT/docker/dev-smoke-test/presence_heartbeat.sh"

echo "== step: mint soak harness tokens =="
MANSIO_TOKEN_A=$(create_dev_token "$USER_A")
MANSIO_TOKEN_B=$(create_dev_token "$USER_B")
export MANSIO_TOKEN_A MANSIO_TOKEN_B
echo "PASS: mint soak harness tokens (exit 0)"

echo "== step: soak_two_agent harness =="
export MANSIO_API_URL="$API_URL"
export MANSIO_USER_A="$USER_A"
export MANSIO_USER_B="$USER_B"
out=$(mktemp)
rc=0
python3 "$SCRIPT_DIR/run.py" >"$out" 2>&1 || rc=$?
SECRET_FOR_REDACT="$MANSIO_DEV_ADMIN_PASSWORD"
_redact <"$out"
rm -f "$out"
if [ "$rc" -ne 0 ]; then
	echo "FAIL: soak_two_agent harness (exit $rc)"
	exit "$rc"
fi
echo "PASS: soak_two_agent harness (exit 0)"

echo "== all steps passed =="
