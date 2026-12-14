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
outdir=$(dirname "$OUT")
if [ -e "$outdir" ] || [ -L "$outdir" ]; then
  [ -L "$outdir" ] && { echo "refusing symlinked output directory $outdir" >&2; exit 1; }
  [ -d "$outdir" ] || { echo "refusing $outdir: not a directory" >&2; exit 1; }
  [ "$(stat -c %u "$outdir")" = "$(id -u)" ] || {
    echo "refusing $outdir: not owned by you" >&2
    exit 1
  }
  mode=$(stat -c %a "$outdir")
  if [ $(( 8#$mode & 077 )) -ne 0 ]; then
    echo "refusing $outdir: mode $mode is not private; chmod 700 $outdir, or build with OUT=$(cd "$(dirname "$0")" && pwd)/probes" >&2
    exit 1
  fi
else
  mkdir -p "$(dirname "$outdir")"
  mkdir -m 700 "$outdir"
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
(cd "$WT" && go build -o "$OUT" ./cmd/probes)
# Record the built release beside the wrappers so the preview can refuse a
# binary built for a different pin.
revision=$(git -C "$WT" rev-parse HEAD)
printf '%s\n' "$revision" > "$(dirname "$OUT")/fullsend-source-revision"
printf '%s\n' "$TAG" > "$(dirname "$OUT")/fullsend-source-ref"
# Compatibility wrappers: older handoff docs call these names directly.
mk_wrapper() {
  name="$1"; sub="$2"
  cat > "$(dirname "$OUT")/$name" <<WRAP
#!/bin/sh
exec "$OUT" $sub "\$@"
WRAP
  chmod 700 "$(dirname "$OUT")/$name"
}
mk_wrapper renderprobe render
mk_wrapper shimprobe shim
mk_wrapper scaffoldprobe scaffold
mk_wrapper templateprobe template
mk_wrapper pollprobe poll
mk_wrapper validate-manifest validate

echo "built $OUT from $(git -C "$WT" rev-parse --short HEAD) (plus renderprobe/shimprobe/scaffoldprobe/templateprobe/pollprobe wrappers)"
