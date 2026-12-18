#!/usr/bin/env bash
# Build the installer and validator from a Fullsend release.
#
#   build-fullsend.sh OUTPUT_DIRECTORY MANIFEST          # manifest mode
#   build-fullsend.sh --ref TAG OUTPUT_DIRECTORY MANIFEST
#   build-fullsend.sh --ref TAG --source-checkout DIR OUTPUT_DIRECTORY MANIFEST
#                                                        # keep the checkout at DIR
#   build-fullsend.sh --ref TAG --without-cli OUTPUT_DIRECTORY MANIFEST
#                                                        # validator only; the
#                                                        # caller verified the CLI
#
# Manifest mode reads github.fullsend_ref from MANIFEST; the preview still
# uses it to render one manifest before a PR exists. --ref builds TAG
# instead, so a person can say "build me v0.58.0" and CI can build the ref
# every manifest agreed on, without editing anything. It proves TAG is a
# release tag that resolves to a commit before anything is built, so a ref
# that does not resolve fails here instead of after 56 repos have been
# compared.
#
# With --without-cli the release's CLI is not built here: hack/fleet.py
# downloads it from the signed release assets and builds only the validator,
# so the two programs in one cache entry come from one ref.
set -euo pipefail

usage="usage: build-fullsend.sh [--ref TAG] [--without-cli] [--source-checkout DIR] OUTPUT_DIRECTORY MANIFEST"

requested_ref=
if [[ "${1:-}" == "--ref" ]]; then
  requested_ref=${2:?$usage}
  shift 2
fi

without_cli=
if [[ "${1:-}" == "--without-cli" ]]; then
  without_cli=1
  shift
fi

keep_source=
if [[ "${1:-}" == "--source-checkout" ]]; then
  keep_source=${2:?$usage}
  shift 2
fi

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
destination=${1:?$usage}
source=${2:?$usage}
source_file=$source
[[ $source_file == /* ]] || source_file="$root/$source"
upstream=https://github.com/fullsend-ai/fullsend.git

fail() {
  echo "$*" >&2
  exit 1
}

if [[ -n $requested_ref ]]; then
  fullsend_ref=$requested_ref
  [[ "$fullsend_ref" =~ ^v[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z][0-9A-Za-z.-]*)?$ ]] ||
    fail "ref $fullsend_ref is not a release tag (expected vX.Y.Z)"
  remote=$(git ls-remote --tags "$upstream" "refs/tags/$fullsend_ref" "refs/tags/$fullsend_ref^{}")
  # An annotated tag lists its tag object and the peeled commit; a lightweight
  # tag lists the commit directly. Either way this is the commit to build.
  release_commit=$(awk -v tag="refs/tags/$fullsend_ref" -v peeled="refs/tags/$fullsend_ref^{}" \
    '$2 == peeled { commit = $1 } $2 == tag { object = $1 } END { print commit ? commit : object }' <<<"$remote")
  [[ -n "$release_commit" ]] ||
    fail "ref $fullsend_ref does not resolve to a release tag on $upstream"
else
  fullsend_ref=$(ruby -ryaml -e '
manifest = YAML.safe_load_file(ARGV.fetch(0), aliases: true)
github = manifest.is_a?(Hash) ? manifest["github"] : nil
ref = github.is_a?(Hash) ? github["fullsend_ref"] : nil
unless ref.is_a?(String) && !ref.empty? && ref != "none"
  abort "manifest must set github.fullsend_ref to a Fullsend ref"
end
unless /\A[a-zA-Z0-9._-]+\z/.match?(ref)
  abort "github.fullsend_ref contains invalid characters: #{ref.inspect}"
end
puts ref
' "$source_file")
  if ! git check-ref-format --branch "$fullsend_ref" >/dev/null 2>&1; then
    fail "github.fullsend_ref is not a valid Git ref: $fullsend_ref"
  fi
fi

mkdir -p "$destination"
destination=$(cd "$destination" && pwd)
source_dir=$(mktemp -d)
trap 'rm -rf "$source_dir"' EXIT
git -C "$source_dir" init --quiet
git -C "$source_dir" fetch --quiet --depth 1 "$upstream" "$fullsend_ref"
revision=$(git -C "$source_dir" rev-parse --verify 'FETCH_HEAD^{commit}')

if [[ -n $requested_ref && "$revision" != "$release_commit" ]]; then
  fail "ref $fullsend_ref resolves to $release_commit, but fetched $revision"
fi

git -C "$source_dir" checkout --quiet --detach "$revision"
printf '%s\n' "$fullsend_ref" > "$destination/fullsend-source-ref"
printf '%s\n' "$revision" > "$destination/fullsend-source-revision"
cp -R "$root/hack/manifest-validator" "$source_dir/cmd/validate-manifest"
# Both programs load a manifest through this package, so it is placed once for
# the validator here and for the renderer by hack/fleet.py.
cp -R "$root/hack/fleetmanifest" "$source_dir/cmd/fleetmanifest"
(
  cd "$source_dir"
  if [[ -z $without_cli ]]; then
    go build -o "$destination/fullsend" ./cmd/fullsend
  fi
  go build -o "$destination/validate-manifest" ./cmd/validate-manifest
)
if [[ -n $without_cli ]]; then
  echo "Built validator from $revision (fullsend ref=$fullsend_ref)"
else
  echo "Built installer and validator from $revision (fullsend ref=$fullsend_ref)"
fi
if [[ -n $keep_source ]]; then
  keep_source_parent=$(cd "$(dirname "$keep_source")" 2>/dev/null && pwd) ||
    fail "the parent of --source-checkout does not exist: $keep_source"
  keep_source="$keep_source_parent/$(basename "$keep_source")"
  case "$keep_source" in
    "$destination"/*) ;;
    *) fail "--source-checkout must be under $destination: $keep_source" ;;
  esac
  [[ ! -e $keep_source ]] ||
    fail "--source-checkout already exists: $keep_source"
  mv "$source_dir" "$keep_source"
  # The shallow fetch keeps the tag in FETCH_HEAD only; the preview resolves
  # the tag in FULLSEND_SRC, so record it in the kept checkout.
  git -C "$keep_source" update-ref "refs/tags/$fullsend_ref" "$revision"
  echo "Kept the pinned checkout at $keep_source"
fi
