#!/usr/bin/env bash
# Amend HEAD to drop AI co-author trailers. Run per commit by
# `git rebase --exec` in strip-ai-coauthor.yml; AI_PATTERN comes from the
# workflow environment. A separate script avoids passing a multi-line
# command to rebase (exec commands cannot contain newlines).
set -euo pipefail

msg=$(git log -1 --format=%B HEAD)
cleaned=$(printf '%s\n' "$msg" | sed -E "/${AI_PATTERN}/d")
# Drop blank lines left at the end so the message keeps its shape.
cleaned=$(printf '%s\n' "$cleaned" | sed -e :a -e '/^\n*$/{$d;N;ba' -e '}')
if [ "$cleaned" != "$msg" ]; then
  git commit --amend -m "$cleaned"
fi
