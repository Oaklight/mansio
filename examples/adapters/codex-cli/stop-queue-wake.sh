#!/usr/bin/env bash
# Codex Stop hook for Mansio idle wake.
#
# Codex runs this after a turn with the Stop payload on stdin. The script
# resolves session_id, waits on the session-scoped Mansio cursor with
# `mansio-agent watch`, and then asks Codex to start a new turn with
# `codex queue`. The queued prompt is fixed, so message content never enters
# argv.
#
# Optional environment:
#   MANSIO_WAKE_TIMEOUT  watcher timeout in seconds (default: 600)
#   MANSIO_WAKE_PROMPT   fixed prompt passed to codex queue
#   MANSIO_CHANNELS      channels for the watcher (default: discover all)
#
# Exit codes: 0 for no message or a queued wake; non-zero when the watcher or
# `codex queue` fails visibly.

set -euo pipefail

payload="$(cat)"
session_id="$(
  printf '%s' "$payload" |
    python3 -c 'import json, sys; print(json.load(sys.stdin).get("session_id") or "")'
)" || exit 0

if [ -z "$session_id" ]; then
  exit 0
fi

watch_timeout="${MANSIO_WAKE_TIMEOUT:-600}"
wake_prompt="${MANSIO_WAKE_PROMPT:-[mansio] Wakeup: the Stop watcher consumed new message(s) and advanced the cursor. Use mansio_read on your subscribed channels before stopping.}"

if mansio-agent watch --format codex --session-id "$session_id" \
  --timeout "$watch_timeout" </dev/null >/dev/null 2>&1; then
  exit 0
else
  rc=$?
fi

if [ "$rc" -ne 2 ]; then
  printf 'mansio codex wake: watcher exited %s\n' "$rc" >&2
  exit "$rc"
fi

if ! codex queue --thread "$session_id" --message "$wake_prompt" >/dev/null 2>&1; then
  printf 'mansio codex wake: codex queue failed for thread %s\n' "$session_id" >&2
  exit 1
fi
