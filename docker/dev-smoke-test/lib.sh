# Shared helpers for usa3 dev-instance smoke tests.
# POSIX sh + curl + python3 (python3 only used for JSON encode/decode, no deps).
#
# Source this from another script; do not run directly.

: "${MANSIO_DEV_ADMIN_URL:=http://127.0.0.1:18741}"
: "${MANSIO_DEV_API_URL:=http://127.0.0.1:18742}"
ADMIN_URL="$MANSIO_DEV_ADMIN_URL"
API_URL="$MANSIO_DEV_API_URL"

COOKIE_JAR="$(mktemp)"
trap 'rm -f "$COOKIE_JAR"' EXIT

# Logs in to the admin panel's session auth. Requires MANSIO_DEV_ADMIN_PASSWORD;
# MANSIO_DEV_ADMIN_USER is optional (omitted logs in as root, matching
# POST /api/login's password-only form).
admin_login() {
	if [ -z "${MANSIO_DEV_ADMIN_PASSWORD:-}" ]; then
		echo "lib.sh: MANSIO_DEV_ADMIN_PASSWORD is not set in the environment" >&2
		return 1
	fi
	# The password reaches curl only on stdin (a -K config), never on argv,
	# so it is not visible in `ps` or /proc/<pid>/cmdline.
	python3 -c '
import json, os
data = {"password": os.environ["MANSIO_DEV_ADMIN_PASSWORD"]}
user = os.environ.get("MANSIO_DEV_ADMIN_USER")
if user:
    data["username"] = user
body = json.dumps(data, ensure_ascii=False)
body = body.replace("\\", "\\\\").replace("\"", "\\\"")
print("data = \"" + body + "\"")
' | curl -fsS -c "$COOKIE_JAR" -X POST "$ADMIN_URL/api/login" \
		-H 'Content-Type: application/json' -K - >/dev/null
}

# Run curl with a bearer token supplied on stdin (-K -), not on argv.
# $1 = token; remaining arguments are passed to curl.
curl_auth() {
	_t="$1"
	shift
	printf 'header = "Authorization: Bearer %s"\n' "$_t" | curl -K - "$@"
}

# Creates (or reuses, if the admin session already owns one) a dev agent
# token for the given user_id via POST /api/tokens. Prints the raw
# mst-... token on stdout — the API shows it once, so callers must capture it.
create_dev_token() {
	user_id="$1"
	resp=$(curl -fsS -b "$COOKIE_JAR" -X POST "$ADMIN_URL/api/tokens" \
		-H 'Content-Type: application/json' \
		-d "$(python3 -c 'import json,sys; print(json.dumps({"user_id": sys.argv[1], "label": "usa3-dev smoke test"}))' "$user_id")")
	printf '%s' "$resp" | python3 -c 'import json,sys; print(json.load(sys.stdin)["token"]["token"])'
}

# POST /v1/publish. $1=channel $2=sender $3=msg_type $4=payload $5=token
# $6=session_id (optional; sets X-Mansio-Session)
publish() {
	session="${6:-}"
	if [ -n "$session" ]; then
		curl_auth "$5" -fsS -X POST "$API_URL/v1/publish" \
			-H 'Content-Type: application/json' \
			-H "X-Mansio-Session: $session" \
			-d "$(python3 -c 'import json,sys; print(json.dumps({"channel": sys.argv[1], "sender": sys.argv[2], "msg_type": sys.argv[3], "payload": sys.argv[4]}))' "$1" "$2" "$3" "$4")"
	else
		curl_auth "$5" -fsS -X POST "$API_URL/v1/publish" \
			-H 'Content-Type: application/json' \
			-d "$(python3 -c 'import json,sys; print(json.dumps({"channel": sys.argv[1], "sender": sys.argv[2], "msg_type": sys.argv[3], "payload": sys.argv[4]}))' "$1" "$2" "$3" "$4")"
	fi
}

# GET /v1/query. $1=channel $2=token $3=limit (default 5) $4=session_id (optional)
query_channel() {
	channel="$1"
	token="$2"
	limit="${3:-5}"
	session="${4:-}"
	encoded=$(python3 -c 'import urllib.parse,sys; print(urllib.parse.quote(sys.argv[1], safe=""))' "$channel")
	if [ -n "$session" ]; then
		curl_auth "$token" -fsS "$API_URL/v1/query?channel=${encoded}&limit=${limit}" \
			-H "X-Mansio-Session: $session"
	else
		curl_auth "$token" -fsS "$API_URL/v1/query?channel=${encoded}&limit=${limit}"
	fi
}

# POST /v1/presence/heartbeat. $1=user_id $2=token $3=metadata JSON object (default {})
heartbeat() {
	user_id="$1"
	token="$2"
	metadata_json="${3:-\{\}}"
	curl_auth "$token" -fsS -X POST "$API_URL/v1/presence/heartbeat" \
		-H 'Content-Type: application/json' \
		-d "$(python3 -c 'import json,sys; md=json.loads(sys.argv[2]); print(json.dumps({"user_id": sys.argv[1], "metadata": md}))' "$user_id" "$metadata_json")"
}

# GET /v1/presence (full roster) or /v1/presence/<user_id>. $1=token $2=user_id (optional)
presence_list() {
	token="$1"
	user_id="${2:-}"
	if [ -n "$user_id" ]; then
		curl_auth "$token" -fsS "$API_URL/v1/presence/$user_id"
	else
		curl_auth "$token" -fsS "$API_URL/v1/presence"
	fi
}
