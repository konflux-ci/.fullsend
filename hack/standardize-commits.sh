#!/usr/bin/env bash
# Rewrite the commit messages of a converge PR branch to the fleet convention,
# with a guard that refuses to push if anything but the message changed.
#
#   ./standardize-commits.sh <owner/repo> <branch> [KFLUXDP-NNNN] [base-branch]
#
# base-branch defaults to main. Pass it for repos whose default branch is
# something else (community-catalog and release-service-catalog default to
# development and have no main at all); all guards still compare against it.
#
# The optional ticket key is for branches whose commits come from
# `fullsend repos install` ("chore: update fullsend per-repo installation"),
# which carry no ticket reference of their own.
#
# Guard: the commit tree and the commit count relative to origin/main are
# compared before and after the rewrite; a mismatch aborts without pushing.
# This is what catches the shallow-clone/amend failure mode that produced
# parentless commits, where GitHub can no longer compute a diff.
set -euo pipefail

repo="${1:?usage: standardize-commits.sh <owner/repo> <branch> [KFLUXDP-NNNN] [base]}"
branch="${2:?usage: standardize-commits.sh <owner/repo> <branch> [KFLUXDP-NNNN] [base]}"
key="${3:-}"
base="${4:-main}"
here="$(cd "$(dirname "$0")" && pwd)"

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

git clone -q "https://github.com/$repo.git" "$work/repo"
cd "$work/repo"
git checkout -q "$branch"
git reset -q --hard "origin/$branch"

tree_before="$(git rev-parse 'HEAD^{tree}')"
count="$(git rev-list --count "origin/$base..HEAD")"
if [ "$count" -eq 0 ]; then
  echo "$repo#$branch: no commits ahead of $base" >&2
  exit 1
fi

# --force-rebase so the exec runs even when the upstream is already an ancestor.
git rebase --force-rebase \
  --exec "git log -1 --format=%B | python3 '$here/commit-message.py' '$key' > .git/msg.$$ && git commit -q --amend -F .git/msg.$$" \
  "HEAD~$count"

tree_after="$(git rev-parse 'HEAD^{tree}')"
count_after="$(git rev-list --count "origin/$base..HEAD")"
over="$(git log --format=%B "origin/$base..HEAD" | awk 'length>72' | wc -l | tr -d ' ')"
if [ "$tree_before" != "$tree_after" ]; then
  echo "$repo#$branch: tree changed ($tree_before -> $tree_after); refusing to push" >&2
  exit 1
fi
if [ "$count" != "$count_after" ]; then
  echo "$repo#$branch: commit count changed ($count -> $count_after); refusing to push" >&2
  exit 1
fi
if [ "$over" != "0" ]; then
  echo "$repo#$branch: $over line(s) still exceed 72 columns; refusing to push" >&2
  exit 1
fi

token="$(printf 'protocol=https\nhost=github.com\n\n' | git credential fill | sed -n 's/^password=//p')"
if [ -z "$token" ]; then
  echo "no GitHub credential available" >&2
  exit 1
fi
GH_TOKEN="$token" git -c 'credential.helper=!f() { echo username=x-access-token; echo "password=$GH_TOKEN"; }; f' \
  push -q --force-with-lease origin "HEAD:refs/heads/$branch"

echo "$repo#$branch: $(git log -1 --format=%s)"
