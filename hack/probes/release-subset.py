#!/usr/bin/env python3
"""Derive the release team's repos.yaml from the fleet manifest.

The output is a strict subset: the fleet header (through the `repos:` line)
and the named entries, byte for byte. Nothing is invented and nothing is
hand-edited; re-run this whenever the fleet manifest changes.

    release-subset.py <fleet-repos.yaml> <out-repos.yaml> [extra repo ...]

Extra names (e.g. konflux-ci/release-service) are added on top of the seven
onboarding repos. konflux-ci/release-service is deliberately excluded until
its converge PR (KFLUXDP-1415, #2140) merges; add it with:

    release-subset.py <fleet> <out> konflux-ci/release-service

Matching is indentation-agnostic: `fullsend repos install` rewrites the
fleet manifest with its own YAML serializer (4-space indent), so a fixed
`^    - name: ` pattern silently matches nothing.
"""
import re
import sys

WANT = {
    'community-catalog', 'internal-services', 'operator-toolkit',
    'release-service-catalog', 'release-service-collectors',
    'release-service-docs', 'release-service-utils',
}


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__.strip().splitlines()[0], file=sys.stderr)
        print("usage: release-subset.py <fleet-repos.yaml> <out-repos.yaml> [extra repo ...]", file=sys.stderr)
        return 2
    want = set(WANT)
    for extra in sys.argv[3:]:
        if '/' not in extra:
            print("extra repo must be owner/name, got %r" % extra, file=sys.stderr)
            return 2
        want.add(extra.split('/')[-1])
    text = open(sys.argv[1]).read()

    m = re.search(r'(?m)^(?P<indent>[ \t]*)repos:\s*$\n', text)
    if not m:
        print("no top-level 'repos:' line in %s" % sys.argv[1], file=sys.stderr)
        return 1
    head_end = m.end()
    header, body = text[:head_end], text[head_end:]

    parts = re.split(r'(?m)^(?P<indent>[ \t]*)- name: ', body)
    out, seen = [header], []
    for i in range(1, len(parts), 2):
        indent, block = parts[i], parts[i + 1]
        name = block.split('\n', 1)[0].strip()
        if name.split('/')[-1] in want:
            out.append(indent + '- name: ' + block)
            seen.append(name)

    if len(set(seen)) != len(want):
        print("subset incomplete: found %d of %d requested entries: %s"
              % (len(set(seen)), len(want), sorted(want - {n.split('/')[-1] for n in seen})),
              file=sys.stderr)
        return 1

    open(sys.argv[2], 'w').write(''.join(out))
    return 0


if __name__ == '__main__':
    sys.exit(main())
