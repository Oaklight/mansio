#!/bin/sh
# usa3_dev_run.sh — the one reviewed entry point for running the usa3 dev
# verification sequence. It reads the dev-only admin password itself
# (never on a command line, never echoed) and runs: an identity/health
# check, admin login, the three PR #581 smoke scripts, then this PR's
# soak_two_agent harness. Every byte of child output streams through a
# redaction filter via a named pipe before being printed — the pipe has
# no backing file, so no raw (unredacted) secret-bearing output is ever
# written to a regular file on disk, even momentarily. It never resets
# the dev database; a login failure reports only the HTTP status and
# stops.
#
# Honest threat model: this defends against the password or a minted
# token landing in this script's own stdout/stderr, in a log file, or on
# a command line visible to `ps`. It does NOT defend against a co-resident
# process with the same privilege (or root) reading this script's own
# environment via /proc/<pid>/environ while it runs, or against someone
# with read access to /root/.mansio-dev/admin-password directly — those
# are the same pre-existing tradeoffs docker/docker-compose.dev.yaml (on
# PR #581) already documents for passing the admin password as an env var
# instead of a CLI arg.
#
# Usage: ./usa3_dev_run.sh <pr581-checkout-path>
#
#   <pr581-checkout-path>  a checkout of PR #581 (agent/coordinator/usa3-dev-instance)
#                          containing docker/dev-smoke-test/{lib.sh,roundtrip.sh,
#                          dm_session.sh,presence_heartbeat.sh}.
#
# By default this targets the real usa3 dev instance's fixed values
# (loopback :18741/:18742, container "mansio-dev", password file
# /root/.mansio-dev/admin-password) and refuses to run against anything
# else. To point it at a disposable local instance for testing this
# script itself, set USA3_DEV_RUN_ALLOW_OVERRIDE=1 *and* the specific
# MANSIO_DEV_* override(s) below — plain env drift without that flag is
# refused rather than silently honored:
#   MANSIO_DEV_PASSWORD_FILE, MANSIO_DEV_ADMIN_URL, MANSIO_DEV_API_URL,
#   MANSIO_DEV_CONTAINER
#   MANSIO_USER_A, MANSIO_USER_B           default soak-agent-a / soak-agent-b
#   SOAK_ITERATIONS, SOAK_INTERVAL_SECONDS passed through to run.py
# piazza-deploy is refused as a target unconditionally, override flag or not.

set -eu

PR581_CHECKOUT="${1:?usage: $0 <pr581-checkout-path>}"

DEFAULT_PASSWORD_FILE="/root/.mansio-dev/admin-password"
DEFAULT_ADMIN_URL="http://127.0.0.1:18741"
DEFAULT_API_URL="http://127.0.0.1:18742"
DEFAULT_CONTAINER="mansio-dev"

PASSWORD_FILE="${MANSIO_DEV_PASSWORD_FILE:-$DEFAULT_PASSWORD_FILE}"
ADMIN_URL="${MANSIO_DEV_ADMIN_URL:-$DEFAULT_ADMIN_URL}"
API_URL="${MANSIO_DEV_API_URL:-$DEFAULT_API_URL}"
CONTAINER="${MANSIO_DEV_CONTAINER:-$DEFAULT_CONTAINER}"
USER_A="${MANSIO_USER_A:-soak-agent-a}"
USER_B="${MANSIO_USER_B:-soak-agent-b}"
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)

case "$CONTAINER" in
piazza-deploy)
	echo "FAIL: identity check (refusing to target piazza-deploy)"
	exit 1
	;;
esac

if [ "$PASSWORD_FILE" != "$DEFAULT_PASSWORD_FILE" ] || [ "$ADMIN_URL" != "$DEFAULT_ADMIN_URL" ] ||
	[ "$API_URL" != "$DEFAULT_API_URL" ] || [ "$CONTAINER" != "$DEFAULT_CONTAINER" ]; then
	if [ "${USA3_DEV_RUN_ALLOW_OVERRIDE:-}" != "1" ]; then
		echo "FAIL: refusing a non-default target/container/password-file without USA3_DEV_RUN_ALLOW_OVERRIDE=1 (local test use only)"
		exit 1
	fi
fi

SECRET_FOR_REDACT=""
CURRENT_FIFO=""

cleanup() {
	[ -n "$CURRENT_FIFO" ] && rm -f "$CURRENT_FIFO"
}
trap cleanup EXIT INT TERM

# Drops any line containing the admin password (once known) or what looks
# like a minted token, from stdin to stdout.
_redact() {
	if [ -n "$SECRET_FOR_REDACT" ]; then
		grep -v -F "$SECRET_FOR_REDACT" || true
	else
		cat
	fi | grep -vE '(mst-|act-)[A-Za-z0-9]' || true
}

# Runs "$@" with stdout+stderr merged, streamed through _redact via a
# named pipe (no backing file — the fifo carries no data at rest) and
# printed directly. Returns the child's real exit code.
_run_redacted() {
	fifo=$(mktemp -u "${TMPDIR:-/tmp}/usa3wrap.XXXXXX")
	mkfifo -m 600 "$fifo"
	CURRENT_FIFO="$fifo"
	"$@" >"$fifo" 2>&1 &
	child_pid=$!
	_redact <"$fifo"
	wait "$child_pid"
	rc=$?
	rm -f "$fifo"
	CURRENT_FIFO=""
	return "$rc"
}

# Same streaming mechanism as _run_redacted, but captures the filtered
# text instead of printing it (for the caller to inspect, e.g. for an
# HTTP status code) — call as: captured=$(_capture_redacted cmd args...).
_capture_redacted() {
	fifo=$(mktemp -u "${TMPDIR:-/tmp}/usa3wrap.XXXXXX")
	mkfifo -m 600 "$fifo"
	CURRENT_FIFO="$fifo"
	"$@" >"$fifo" 2>&1 &
	child_pid=$!
	_redact <"$fifo"
	wait "$child_pid"
	rc=$?
	rm -f "$fifo"
	CURRENT_FIFO=""
	return "$rc"
}

run_step() {
	step_name="$1"
	shift
	echo "== step: $step_name =="
	if _run_redacted "$@"; then
		echo "PASS: $step_name (exit 0)"
	else
		rc=$?
		echo "FAIL: $step_name (exit $rc)"
		exit "$rc"
	fi
}

echo "== step: identity check =="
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
login_output=$(_capture_redacted admin_login) && login_rc=0 || login_rc=$?
if [ "$login_rc" -eq 0 ]; then
	echo "PASS: admin login (exit 0)"
else
	http_status=$(printf '%s\n' "$login_output" | grep -oE 'error: [0-9]{3}' | grep -oE '[0-9]{3}' | tail -n1 || true)
	echo "FAIL: admin login (HTTP ${http_status:-unknown}) — not resetting the database"
	exit "$login_rc"
fi

run_step "roundtrip smoke test" "$PR581_CHECKOUT/docker/dev-smoke-test/roundtrip.sh"
run_step "dm session smoke test" "$PR581_CHECKOUT/docker/dev-smoke-test/dm_session.sh"
run_step "presence heartbeat smoke test" "$PR581_CHECKOUT/docker/dev-smoke-test/presence_heartbeat.sh"

echo "== step: mint soak harness tokens =="
MANSIO_TOKEN_A=$(create_dev_token "$USER_A")
MANSIO_TOKEN_B=$(create_dev_token "$USER_B")
export MANSIO_TOKEN_A MANSIO_TOKEN_B
echo "PASS: mint soak harness tokens (exit 0)"

export MANSIO_API_URL="$API_URL"
export MANSIO_USER_A="$USER_A"
export MANSIO_USER_B="$USER_B"
run_step "soak_two_agent harness" python3 "$SCRIPT_DIR/run.py"

echo "== all steps passed =="
