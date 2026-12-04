#!/usr/bin/env bash
# Build the installer and validator from a Fullsend release.
#
#   build-fullsend.sh OUTPUT_DIRECTORY MANIFEST      # manifest mode
#   build-fullsend.sh --pin OUTPUT_DIRECTORY PIN     # fleet pin mode
#
# Manifest mode reads github.fullsend_ref from MANIFEST; the preview probes
# still use it to render one manifest before a PR exists. Pin mode reads the
# single-line fleet pin and additionally proves the pin is a release tag that
# resolves to a commit before anything is built, so a pin that does not
# resolve fails here instead of after 56 repos have been compared.
set -euo pipefail

pin_mode=false
if [[ "${1:-}" == "--pin" ]]; then
  pin_mode=true
  shift
fi

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
destination=${1:?usage: build-fullsend.sh [--pin] OUTPUT_DIRECTORY MANIFEST|PIN_FILE}
source=${2:?usage: build-fullsend.sh [--pin] OUTPUT_DIRECTORY MANIFEST|PIN_FILE}
source_file=$source
[[ $source_file == /* ]] || source_file="$root/$source"
upstream=https://github.com/fullsend-ai/fullsend.git

fail() {
  echo "$*" >&2
  exit 1
}

if [[ $pin_mode == true ]]; then
  # One definition of the pin-file contract, shared with the pin checks.
  if ! fullsend_ref=$(python3 "$root/hack/check_fleet_pin.py" pin "$source_file"); then
    exit 1
  fi
  [[ "$fullsend_ref" =~ ^v[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z][0-9A-Za-z.-]*)?$ ]] ||
    fail "fleet pin $fullsend_ref is not a release tag (expected vX.Y.Z)"
  remote=$(git ls-remote --tags "$upstream" "refs/tags/$fullsend_ref" "refs/tags/$fullsend_ref^{}")
  # An annotated tag lists its tag object and the peeled commit; a lightweight
  # tag lists the commit directly. Either way this is the commit to build.
  release_commit=$(awk -v tag="refs/tags/$fullsend_ref" -v peeled="refs/tags/$fullsend_ref^{}" \
    '$2 == peeled { commit = $1 } $2 == tag { object = $1 } END { print commit ? commit : object }' <<<"$remote")
  [[ -n "$release_commit" ]] ||
    fail "fleet pin $fullsend_ref does not resolve to a release tag on $upstream"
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

if [[ $pin_mode == true && "$revision" != "$release_commit" ]]; then
  fail "fleet pin $fullsend_ref resolves to $release_commit, but fetched $revision"
fi

git -C "$source_dir" checkout --quiet --detach "$revision"
printf '%s\n' "$fullsend_ref" > "$destination/fullsend-source-ref"
printf '%s\n' "$revision" > "$destination/fullsend-source-revision"
cp -R "$root/hack/manifest-validator" "$source_dir/cmd/fleet-manifest-validate"
(
  cd "$source_dir"
  go build -o "$destination/fullsend" ./cmd/fullsend
  go build -o "$destination/validate-manifest" ./cmd/fleet-manifest-validate
)
echo "Built installer and validator from $revision (fullsend ref=$fullsend_ref)"
