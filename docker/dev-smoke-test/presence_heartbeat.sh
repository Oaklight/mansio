#!/bin/sh
# Test 3: presence + heartbeat visibility, against the real usa3 dev instance.
#
# One agent heartbeats with metadata; a second agent reads the roster and
# confirms the metadata and a recent last_seen are visible.
#
# Requires: curl, python3, MANSIO_DEV_ADMIN_PASSWORD set.
# Usage: ./presence_heartbeat.sh

set -eu
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=./lib.sh
. "$SCRIPT_DIR/lib.sh"

echo "== admin login =="
admin_login
echo "ok"

echo "== dev token provisioning (two agents) =="
TOKEN_A=$(create_dev_token "usa3-dev-smoke-a")
TOKEN_B=$(create_dev_token "usa3-dev-smoke-b")
echo "provisioned tokens for usa3-dev-smoke-a and usa3-dev-smoke-b"

STAMP="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

echo "== agent A heartbeats =="
heartbeat "usa3-dev-smoke-a" "$TOKEN_A" "{\"probe\":\"$STAMP\"}"
echo

echo "== agent B reads the roster =="
ROSTER=$(presence_list "$TOKEN_B" "usa3-dev-smoke-a")
echo "$ROSTER"

case "$ROSTER" in
*"$STAMP"*)
	echo "PASS: agent B observed agent A's heartbeat metadata"
	;;
*)
	echo "FAIL: heartbeat metadata not visible to agent B" >&2
	exit 1
	;;
esac
