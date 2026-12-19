#!/usr/bin/env bash
# Prepare isolated storage and checkouts on lambda10.
# Never deletes existing work, overwrites files, or runs benchmarks.
set -euo pipefail
umask 077

usage() {
	cat <<'USAGE'
Usage: prepare_lambda10.sh [--help]

Environment overrides:
  MANSIO_SHARED_ROOT  Durable NFSv4 root (default: $HOME/ml_lab/mansio-v1)
  MANSIO_LOCAL_ACTIVE Local ext4 active-state dir (default: /var/tmp/$USER/mansio-v1/active)
  MANSIO_REPO_URL     Git remote URL (default: https://github.com/Oaklight/mansio.git)
  MANSIO_REF          Checked-out ref for the main checkout (default: main)
  MANSIO_PR_REFS      Space-separated refs for detached worktrees
                      (default: "v1/minimal-core v1/artifact-reduction")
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

SHARED_ROOT="${MANSIO_SHARED_ROOT:-$HOME/ml_lab/mansio-v1}"
LOCAL_ACTIVE="${MANSIO_LOCAL_ACTIVE:-/var/tmp/$(id -un)/mansio-v1/active}"
REPO_URL="${MANSIO_REPO_URL:-https://github.com/Oaklight/mansio.git}"
MAIN_REF="${MANSIO_REF:-main}"
PR_REFS="${MANSIO_PR_REFS-v1/minimal-core v1/artifact-reduction}"

shared_resolved="$(readlink -m "$SHARED_ROOT")"
shared_parent="$(dirname "$shared_resolved")"
if [ ! -d "$shared_parent" ]; then
	printf 'ERROR: shared-root parent does not exist: %s\n' "$shared_parent" >&2
	exit 1
fi
shared_fs="$(findmnt -no FSTYPE -T "$shared_parent" 2>/dev/null || true)"
case "$shared_fs" in
nfs | nfs4)
	;;
*)
	printf 'ERROR: shared root %s resolves to %s, which is not NFS: %s\n' \
		"$SHARED_ROOT" "$shared_resolved" "${shared_fs:-unknown}" >&2
	exit 1
	;;
esac

active_resolved="$(readlink -m "$LOCAL_ACTIVE")"
case "$active_resolved/" in
"$shared_resolved/"*)
	printf 'ERROR: active state dir must not be inside the shared NFS root\n' >&2
	exit 1
	;;
esac
if [ ! -d "$(dirname "$active_resolved")" ]; then
	mkdir -p "$(dirname "$active_resolved")"
fi
active_fs="$(findmnt -no FSTYPE -T "$(dirname "$active_resolved")" 2>/dev/null || true)"
if [ "$active_fs" != "ext4" ]; then
	printf 'ERROR: active state parent for %s is %s, expected ext4\n' \
		"$active_resolved" "${active_fs:-unknown}" >&2
	exit 1
fi

mkdir -p \
	"$shared_resolved/artifacts" \
	"$shared_resolved/results" \
	"$shared_resolved/logs" \
	"$shared_resolved/checkouts" \
	"$active_resolved"
chmod 700 "$shared_resolved" "$shared_resolved/artifacts" "$shared_resolved/results" \
	"$shared_resolved/logs" "$shared_resolved/checkouts" "$active_resolved"
chmod g-s "$shared_resolved" "$shared_resolved/artifacts" "$shared_resolved/results" \
	"$shared_resolved/logs" "$shared_resolved/checkouts" "$active_resolved" 2>/dev/null || true

checkout="$shared_resolved/checkouts/mansio-v1"
if [ -d "$checkout/.git" ]; then
	if [ -n "$(git -C "$checkout" status --porcelain)" ]; then
		printf 'ERROR: checkout is dirty, refusing to update: %s\n' "$checkout" >&2
		exit 1
	fi
	git -C "$checkout" fetch --prune origin
else
	if [ -e "$checkout" ]; then
		printf 'ERROR: checkout path exists without .git: %s\n' "$checkout" >&2
		exit 1
	fi
	git clone --origin origin "$REPO_URL" "$checkout"
fi
git -C "$checkout" fetch --prune origin

if git -C "$checkout" rev-parse --verify --quiet \
	"refs/remotes/origin/$MAIN_REF^{commit}" >/dev/null; then
	target_commit="$(git -C "$checkout" rev-parse "refs/remotes/origin/$MAIN_REF^{commit}")"
else
	printf 'ERROR: remote ref not found: refs/remotes/origin/%s in %s\n' \
		"$MAIN_REF" "$checkout" >&2
	exit 1
fi
if [ -n "$(git -C "$checkout" status --porcelain)" ]; then
	printf 'ERROR: checkout became dirty before checkout: %s\n' "$checkout" >&2
	exit 1
fi
git -C "$checkout" checkout --detach "$target_commit"
chmod 700 "$checkout"
chmod g-s "$checkout" 2>/dev/null || true

git -C "$checkout" worktree prune
for ref in $PR_REFS; do
	if ! git -C "$checkout" rev-parse --verify --quiet \
		"refs/remotes/origin/$ref^{commit}" >/dev/null; then
		printf 'WARN: remote ref not found, skipping worktree: %s\n' "$ref" >&2
		continue
	fi
	commit="$(git -C "$checkout" rev-parse "refs/remotes/origin/$ref^{commit}")"
	worktree="$shared_resolved/checkouts/$(printf '%s' "$ref" | tr '/_' '--')"
	if [ -d "$worktree" ]; then
		if [ -n "$(git -C "$worktree" status --porcelain 2>/dev/null)" ]; then
			printf 'ERROR: worktree is dirty, refusing to update: %s\n' "$worktree" >&2
			exit 1
		fi
		git -C "$worktree" checkout --detach "$commit"
	else
		git -C "$checkout" worktree add --detach "$worktree" "$commit"
	fi
	chmod 700 "$worktree"
	chmod g-s "$worktree" 2>/dev/null || true
done
# git worktree list is the source of truth for registered worktrees.
git -C "$checkout" worktree prune

printf 'shared_root=%s\n' "$shared_resolved"
printf 'active_root=%s\n' "$active_resolved"
printf 'checkout=%s\n' "$checkout"
printf 'checkout_commit=%s\n' "$target_commit"
printf 'export MANSIO_SHARED_ROOT=%q\n' "$shared_resolved"
printf 'export MANSIO_LOCAL_ACTIVE=%q\n' "$active_resolved"
printf 'export MANSIO_CAS_ROOT=%q\n' "$shared_resolved/artifacts"
printf 'export MANSIO_CAS_DB=%q\n' "$active_resolved/artifacts.db"
