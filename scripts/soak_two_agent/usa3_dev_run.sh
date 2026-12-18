#!/bin/sh
# usa3_dev_run.sh — the one reviewed entry point for running the usa3 dev
# verification sequence: an identity/health check, admin login, the three
# PR #581 smoke scripts, then this PR's soak_two_agent harness.
#
# The admin password is read from a file into a shell variable and used
# only for one HTTP call, piped to curl via stdin (--data-binary @-) so it
# never appears as a command-line argument to any process this script
# starts directly. Nothing this script prints is derived from the
# password or a minted token, so there is no output to redact. It never
# resets the dev database; a login failure reports only the HTTP status
# and stops.
#
# Long-running children (the smoke scripts, the soak harness) run in
# their own process group (via setsid). SIGTERM/SIGINT/SIGHUP to this
# script kill that whole group and wait for it, so nothing is left
# orphaned.
#
# Honest threat model: this defends against the password or a token
# landing on a command line visible to `ps`/`/proc/<pid>/cmdline`. It does
# NOT defend against a co-resident same-privilege (or root) process
# reading this script's own environment via `/proc/<pid>/environ` — the
# admin login step and the three PR #581 smoke scripts it invokes still
# receive the password/tokens via env, which those scripts need to run.
# The three PR #581 smoke scripts have their own, separately scoped
# admin_login implementation (docker/dev-smoke-test/lib.sh) that is not
# modified by this script; any residual exposure inside their own
# subprocesses is out of this PR's scope.
#
# Usage: ./usa3_dev_run.sh <pr581-checkout-path>
#
# By default this targets the real usa3 dev instance's fixed values
# (loopback :18741/:18742, container "mansio-dev", password file
# /root/.mansio-dev/admin-password) and refuses to run against anything
# else. For local testing of this script itself, set
# USA3_DEV_RUN_ALLOW_OVERRIDE=1 *and* the specific MANSIO_DEV_* override(s)
# below — plain env drift without that flag is refused:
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

CHILD_PID=""
COOKIE_JAR=""

cleanup() {
	if [ -n "$CHILD_PID" ] && kill -0 "$CHILD_PID" 2>/dev/null; then
		if command -v setsid >/dev/null 2>&1; then
			kill -TERM -- "-$CHILD_PID" 2>/dev/null || true
		else
			kill -TERM "$CHILD_PID" 2>/dev/null || true
		fi
		waited=0
		while [ "$waited" -lt 30 ] && kill -0 "$CHILD_PID" 2>/dev/null; do
			sleep 0.1
			waited=$((waited + 1))
		done
		if kill -0 "$CHILD_PID" 2>/dev/null; then
			if command -v setsid >/dev/null 2>&1; then
				kill -KILL -- "-$CHILD_PID" 2>/dev/null || true
			else
				kill -KILL "$CHILD_PID" 2>/dev/null || true
			fi
		fi
	fi
	if [ -n "$COOKIE_JAR" ]; then
		rm -f "$COOKIE_JAR"
	fi
	return 0
}
on_signal() {
	cleanup
	trap - EXIT
	exit 143
}
trap cleanup EXIT
trap on_signal INT TERM HUP

# Runs "$@" in its own process group (setsid, when available) so a
# SIGTERM/SIGINT/SIGHUP to this script (handled above) can kill the whole
# group and leave no orphan. Prints the child's own stdout/stderr
# directly — none of these commands are given the password, and none of
# their own output contains it or a minted token.
run_step() {
	step_name="$1"
	shift
	echo "== step: $step_name =="
	if command -v setsid >/dev/null 2>&1; then
		setsid "$@" &
	else
		"$@" &
	fi
	CHILD_PID=$!
	wait "$CHILD_PID"
	rc=$?
	CHILD_PID=""
	if [ "$rc" -ne 0 ]; then
		echo "FAIL: $step_name (exit $rc)"
		exit "$rc"
	fi
	echo "PASS: $step_name (exit 0)"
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

echo "== step: admin login =="
MANSIO_DEV_ADMIN_PASSWORD=$(cat "$PASSWORD_FILE")
export MANSIO_DEV_ADMIN_PASSWORD
COOKIE_JAR=$(mktemp "${TMPDIR:-/tmp}/usa3wrap-cookie.XXXXXX")
chmod 600 "$COOKIE_JAR"

# Builds the login JSON body from the env var (python3 -c never takes the
# password as a CLI argument) and pipes it into curl's stdin — the
# password never appears on curl's own command line either. -w reports
# the HTTP status directly; any error body/detail is discarded.
login_body=$(python3 -c '
import json, os
print(json.dumps({"password": os.environ["MANSIO_DEV_ADMIN_PASSWORD"]}))
')
login_status=$(printf '%s' "$login_body" | curl -sS -o /dev/null -w '%{http_code}' \
	-c "$COOKIE_JAR" -X POST "$ADMIN_URL/api/login" \
	-H 'Content-Type: application/json' --data-binary @- 2>/dev/null) || login_status="000"
unset login_body

if [ "$login_status" != "200" ]; then
	echo "FAIL: admin login (HTTP $login_status) — not resetting the database"
	exit 1
fi
echo "PASS: admin login (HTTP 200)"

run_step "roundtrip smoke test" "$PR581_CHECKOUT/docker/dev-smoke-test/roundtrip.sh"
run_step "dm session smoke test" "$PR581_CHECKOUT/docker/dev-smoke-test/dm_session.sh"
run_step "presence heartbeat smoke test" "$PR581_CHECKOUT/docker/dev-smoke-test/presence_heartbeat.sh"

echo "== step: mint soak harness tokens =="
# Builds each request body from an argv user_id (not a secret) via
# python3, pipes it to curl via stdin, and reads the minted token only
# from curl's response body on stdin of the second python3 — the token
# is never a CLI argument anywhere, only ever captured via command
# substitution into a shell variable and later passed to run.py via env.
mint_token() {
	user_id="$1"
	body=$(python3 -c 'import json, sys; print(json.dumps({"user_id": sys.argv[1], "label": "soak e2e harness"}))' "$user_id")
	printf '%s' "$body" | curl -fsS -b "$COOKIE_JAR" -X POST "$ADMIN_URL/api/tokens" \
		-H 'Content-Type: application/json' --data-binary @- |
		python3 -c 'import json, sys; print(json.load(sys.stdin)["token"]["token"])'
}
MANSIO_TOKEN_A=$(mint_token "$USER_A")
MANSIO_TOKEN_B=$(mint_token "$USER_B")
export MANSIO_TOKEN_A MANSIO_TOKEN_B
rm -f "$COOKIE_JAR"
COOKIE_JAR=""
unset MANSIO_DEV_ADMIN_PASSWORD
echo "PASS: mint soak harness tokens (exit 0)"

export MANSIO_API_URL="$API_URL"
export MANSIO_USER_A="$USER_A"
export MANSIO_USER_B="$USER_B"
run_step "soak_two_agent harness" python3 "$SCRIPT_DIR/run.py"

echo "== all steps passed =="
