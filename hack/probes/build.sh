#!/usr/bin/env bash
# Build the probes binary against a pinned fullsend release.
#
#   ./build.sh [ref] [tag]
#
# Defaults match the day-0 manifest (v0.56.1). Copies main.go into a worktree of
# the fullsend source at <ref> and builds it there, so internal packages line up
# with that release.
set -euo pipefail

REF="${1:-27c1d6ce1d384fa8b85b6789653fb3505d93c9d3}"
TAG="${2:-v0.56.1}"
SRC="${FULLSEND_SRC:-$HOME/Projects/cve-rollout/sources/fullsend}"
WT="${WORKTREE:-/tmp/fs-$TAG}"
OUT="${OUT:-/tmp/bin/probes}"
case "$OUT" in
  /*) ;;
  *) OUT="$PWD/$OUT" ;;
esac
outdir=$(dirname "$OUT")
parent=$(dirname "$outdir")
refuse() { echo "refusing $1" >&2; exit 1; }
require_private_dir() {
  dir=$1
  [ -L "$dir" ] && refuse "$dir: is a symlink"
  [ -d "$dir" ] || refuse "$dir: not a directory"
  [ "$(stat -c %u "$dir")" = "$(id -u)" ] || refuse "$dir: not owned by you"
  mode=$(stat -c %a "$dir")
  [ $(( 8#$mode & 077 )) -eq 0 ] || refuse "$dir: mode $mode is not private; move it aside and rerun"
}
check_chain() {
  current=""
  IFS='/' read -r -a parts <<< "$1"
  for part in "${parts[@]}"; do
    [ -z "$part" ] && continue
    current="$current/$part"
    [ -L "$current" ] && refuse "$current: is a symlink"
    [ -e "$current" ] || continue
    owner=$(stat -c %u "$current")
    mode=$(stat -c %a "$current")
    if [ "$owner" != "$(id -u)" ] && [ "$owner" != "0" ]; then
      if [ $(( 8#$mode & 01000 )) -eq 0 ] || [ $(( 8#$mode & 0002 )) -eq 0 ]; then
        refuse "$current: not owned by you or root"
      fi
    fi
    if [ "$current" != "$outdir" ]; then
      if [ $(( 8#$mode & 0022 )) -ne 0 ] && [ $(( 8#$mode & 01000 )) -eq 0 ]; then
        refuse "$current: shared and not sticky"
      fi
    fi
  done
}
check_chain "$outdir"
[ -d "$parent" ] || mkdir -p "$parent"
if [ -e "$outdir" ] || [ -L "$outdir" ]; then
  require_private_dir "$outdir"
else
  mkdir -m 700 "$outdir" || refuse "$outdir: cannot create private directory"
  require_private_dir "$outdir"
fi

want=$(git -C "$SRC" rev-parse "$REF^{commit}")
if [ -d "$WT" ]; then
  have=$(git -C "$WT" rev-parse --verify HEAD 2>/dev/null) || {
    echo "$WT exists but is not a fullsend worktree; remove it or set WORKTREE" >&2
    exit 1
  }
  if [ "$have" != "$want" ]; then
    git -C "$WT" checkout --detach "$REF" >/dev/null
  fi
else
  git -C "$SRC" worktree add --detach "$WT" "$REF" >/dev/null
fi

mkdir -p "$WT/cmd/probes"
cp "$(dirname "$0")/main.go" "$WT/cmd/probes/main.go"
stage=$(mktemp -d "$outdir/.stage.XXXXXX")
trap 'rm -rf "$stage"' EXIT
(cd "$WT" && go build -o "$stage/probes" ./cmd/probes)
# Record the built release beside the wrappers so the preview can refuse a
# binary built for a different pin. Stage and rename so an existing symlink is
# replaced, never followed.
revision=$(git -C "$WT" rev-parse HEAD)
printf '%s\n' "$revision" > "$stage/fullsend-source-revision"
printf '%s\n' "$TAG" > "$stage/fullsend-source-ref"
mk_wrapper() {
  name="$1"; sub="$2"
  cat > "$stage/$name" <<WRAP
#!/bin/sh
exec "$OUT" $sub "\$@"
WRAP
  chmod 700 "$stage/$name"
}
mk_wrapper renderprobe render
mk_wrapper shimprobe shim
mk_wrapper scaffoldprobe scaffold
mk_wrapper templateprobe template
mk_wrapper pollprobe poll
mk_wrapper validate-manifest validate
for name in probes fullsend-source-revision fullsend-source-ref \
  renderprobe shimprobe scaffoldprobe templateprobe pollprobe validate-manifest; do
  mv -f "$stage/$name" "$outdir/$name"
done

echo "built $OUT from $(git -C "$WT" rev-parse --short HEAD) (plus renderprobe/shimprobe/scaffoldprobe/templateprobe/pollprobe wrappers)"
