#!/bin/sh
# Test 1: two-agent channel roundtrip, against the real usa3 dev instance.
#
# Health check, then admin-login + dev-token provisioning (non-interactive),
# then a publish/query roundtrip on a throwaway channel.
#
# Requires: curl, python3, MANSIO_DEV_ADMIN_PASSWORD set.
# Optional: MANSIO_DEV_ADMIN_URL (default http://127.0.0.1:18741),
#           MANSIO_DEV_API_URL (default http://127.0.0.1:18742),
#           MANSIO_DEV_ADMIN_USER (default: root login).
#
# Usage: ./roundtrip.sh

set -eu
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=./lib.sh
. "$SCRIPT_DIR/lib.sh"

echo "== health check =="
curl -fsS "$API_URL/health"
echo

echo "== admin login =="
admin_login
echo "ok"

echo "== dev token provisioning =="
TOKEN=$(create_dev_token "usa3-dev-smoke")
echo "provisioned a token for user_id=usa3-dev-smoke"

STAMP="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
# Unique channel per run: the query returns the oldest `limit` messages, so a
# fixed channel stops showing the new message after `limit` earlier runs.
RUN_ID="$(date -u +%Y%m%dt%H%M%Sz)-$$"
CHANNEL="broadcast:usa3-dev-smoke-roundtrip-$RUN_ID"

echo "== publish =="
PUBLISH_BODY=$(publish "$CHANNEL" "usa3-dev-smoke" "note" "roundtrip-$STAMP" "$TOKEN")
echo "$PUBLISH_BODY"

echo "== query =="
READ_BODY=$(query_channel "$CHANNEL" "$TOKEN" 5)
echo "$READ_BODY"

case "$READ_BODY" in
*"roundtrip-$STAMP"*)
	echo "PASS: roundtrip message observed"
	;;
*)
	echo "FAIL: roundtrip message not found in query response" >&2
	exit 1
	;;
esac
