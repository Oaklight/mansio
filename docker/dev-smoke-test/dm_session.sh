#!/bin/sh
# Test 2: session-scoped directed DM, against the real usa3 dev instance.
#
# Agent A sends a directed DM to one session of agent B
# (dm:<a>:<b>:<session>). That session of B must see it; a different
# session of B must not. A reads it back from a session-less request,
# since the sender reads from any of its own sessions.
#
# Requires: curl, python3, MANSIO_DEV_ADMIN_PASSWORD set.
# Usage: ./dm_session.sh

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
# Unique sessions per run: the DM query returns the oldest `limit` messages, so
# a fixed session stops showing the new message after `limit` earlier runs.
RUN_ID="$(date -u +%Y%m%dt%H%M%Sz)-$$"
SESSION_1="smoke-s1-$RUN_ID"
SESSION_2="smoke-s2-$RUN_ID"
CHANNEL="dm:usa3-dev-smoke-a:usa3-dev-smoke-b:$SESSION_1"

echo "== A sends a directed DM to B's session $SESSION_1 =="
publish "$CHANNEL" "usa3-dev-smoke-a" "note" "dm-$STAMP" "$TOKEN_A"
echo

echo "== B reads from session $SESSION_1 (must see it) =="
READ_MATCHING=$(query_channel "$CHANNEL" "$TOKEN_B" 5 "$SESSION_1")
echo "$READ_MATCHING"
case "$READ_MATCHING" in
*"dm-$STAMP"*)
	echo "PASS: B's matching session observed the DM"
	;;
*)
	echo "FAIL: B's matching session did not observe the DM" >&2
	exit 1
	;;
esac

echo "== B reads from session $SESSION_2 (must NOT see it) =="
set +e
READ_OTHER=$(query_channel "$CHANNEL" "$TOKEN_B" 5 "$SESSION_2" 2>&1)
OTHER_STATUS=$?
set -e
if [ "$OTHER_STATUS" -eq 0 ] && echo "$READ_OTHER" | grep -q "dm-$STAMP"; then
	echo "FAIL: B's other session observed a DM scoped to a different session" >&2
	exit 1
fi
echo "PASS: B's other session did not observe the DM (status=$OTHER_STATUS)"

echo "== A reads it back from a session-less request (sender reads from any session) =="
READ_SENDER=$(query_channel "$CHANNEL" "$TOKEN_A" 5)
echo "$READ_SENDER"
case "$READ_SENDER" in
*"dm-$STAMP"*)
	echo "PASS: sender A observed its own DM without a session header"
	;;
*)
	echo "FAIL: sender A could not read back its own DM" >&2
	exit 1
	;;
esac
