#!/usr/bin/env python3
"""Decide the nightly drift issues for one manifest, and render their bodies.

Given one manifest, the `fullsend repos status --json` payload for it, the run
URL that produced it, and the fullsend-drift issues that already exist, decide
one action per repository and, where a body is needed, render it. This is the
decision half of the nightly drift report: it reads no credential and reaches
no network. The job that supplies the inputs and performs the actions is
KFLUXDP-1474.

usage:
  drift_report.py --manifest MANIFEST --json STATUS --run-url URL \\
      --issues ISSUES

STATUS is the payload `check_status.py` also reads. ISSUES is a JSON list of
the existing drift issues, each {"number": int, "title": str, "state": "open"
or "closed"}; the state is read case-insensitively. An issue is attributed to a
repository by its title; the report opens issues titled
`fullsend drift: <owner>/<repo>`.

Output: one JSON object on stdout, records sorted by repository.

  {
    "records": [
      {"repo": "konflux-ci/one", "action": "open", "issue": null,
       "title": "fullsend drift: konflux-ci/one", "body": "..."},
      {"repo": "konflux-ci/two", "action": "update", "issue": 7,
       "title": "fullsend drift: konflux-ci/two", "body": "..."},
      {"repo": "konflux-ci/three", "action": "close", "issue": 9,
       "title": "fullsend drift: konflux-ci/three", "body": null},
      {"repo": "konflux-ci/four", "action": "none", "issue": null,
       "title": "fullsend drift: konflux-ci/four", "body": null}
    ]
  }

`action` is one of:

  open    drift and no issue                   -> create `title` and `body`
  update  drift and an open issue              -> rewrite that issue's body
  reopen  drift and only a closed issue        -> reopen the newest, set body
  close   observed no drift and an open issue  -> close it
  none    nothing to do; `issue` and `body` null

A repository whose only drift is declared expected behaves like a converged
one: any open issue is closed. A mixed report still opens, updates or reopens,
lists only the undeclared fields, and names the declared ones in one line.

A repository is drifted when the payload lists at least one drift field. An
error is neither drift nor evidence of convergence: a repository that errored
gets `none` whether or not it has an issue, so a failed run neither opens,
rewrites nor closes anything. Only a repository the payload observes as
converged (no drift, no error) closes its issue. A repository the payload does
not mention is not observed by this run; because this report sees one
manifest, its issue may belong to another manifest, so it gets `none` rather
than a close that could hit a repository this run does not own.

Repository names are compared case-insensitively, as manifest matching is.
The payload must cover the manifest. A declared entry the payload omits, a
payload row the manifest does not declare, a repository named twice in any
capitalization, a drift whose expected or actual is not text, or a repository
with more than one open drift issue cannot be checked (exit 2).

The body is stable across runs with the same drift: fields are sorted by name,
there is no timestamp, and the only line that changes is the run link. It looks
like this:

  <!-- fullsend drift: konflux-ci/one -->

  `konflux-ci/one` no longer matches its fullsend manifest declaration.
  The drifted fields are listed below, sorted by name.

  - `.github/workflows/fullsend.yml`
    - expected: `x`
    - actual: `y`

  Observed by: <run URL>

The transport and label are left to KFLUXDP-1474.

`build_report` takes the same inputs as data and returns the same records; it
is the seam the tests use. Its `expected_drift` argument is the single seam for
KFLUXDP-1468: a mapping from repository name to the drift fields its reviewed
`expected-drift.yaml` declares structural. Drift made only of those fields is
not tracked, so it closes an open issue exactly as convergence does; a mixed
report lists only the undeclared fields and adds one line naming the declared
ones and where they are declared. It defaults to nothing expected; reading the
file beside a manifest is the caller's job.

Exit status: 0 decided, 2 could not check. On 2 nothing is printed to stdout.
"""

import argparse
import json
import re
import sys

from check_status import (
    CannotCheck,
    attach_rows,
    declared_entries,
    declared_fields,
    parse_manifest,
    parse_payload,
    read_text,
)

EXIT_DECIDED = 0
EXIT_CANNOT_CHECK = 2

TITLE_PREFIX = "fullsend drift: "


def title_for(name):
    return TITLE_PREFIX + name


def repo_from_title(title):
    """The repository an issue title names, or CannotCheck if it names none."""
    if not isinstance(title, str) or not title.startswith(TITLE_PREFIX):
        raise CannotCheck(f"issue title is not a fullsend drift title: {title!r}")
    name = title[len(TITLE_PREFIX):]
    owner, sep, repo = name.partition("/")
    if not sep or not owner or not repo or "/" in repo:
        raise CannotCheck(f"issue title names no repository: {title!r}")
    return name


def repo_key(name):
    """Repository names are case-insensitive, as manifest matching is."""
    return name.lower()


def parse_issues(issues):
    """Validate the existing issues and group them by the repository they name."""
    if not isinstance(issues, list):
        raise CannotCheck("the existing issues are not a list")
    grouped = {}
    for index, item in enumerate(issues):
        if not isinstance(item, dict):
            raise CannotCheck(f"existing issue {index} is not an object")
        number = item.get("number")
        if not isinstance(number, int) or isinstance(number, bool):
            raise CannotCheck(f"existing issue {index} has no issue number")
        state = item.get("state")
        if not isinstance(state, str) or state.lower() not in ("open", "closed"):
            raise CannotCheck(
                f"existing issue {index} has state {state!r}, not open or closed"
            )
        state = state.lower()
        name = repo_from_title(item.get("title"))
        grouped.setdefault(repo_key(name), []).append(
            {
                "number": number,
                "title": item["title"],
                "state": state,
                "repo": name,
            }
        )
    for items in grouped.values():
        if sum(1 for item in items if item["state"] == "open") > 1:
            raise CannotCheck(
                f"{items[0]['repo']} has more than one open drift issue"
            )
    return grouped


def index_rows(rows):
    """Map a case-insensitive repository key to its row, refusing a repeat."""
    by_key = {}
    for row in rows:
        key = repo_key(row["name"])
        if key in by_key:
            raise CannotCheck(
                f"the status payload mentions {row['name']} more than once"
            )
        by_key[key] = row
    return by_key


def require_text_drifts(rows):
    """The body and its sort key need text, not arbitrary JSON values."""
    for row in rows:
        for drift in row["drifts"]:
            for key in ("expected", "actual"):
                if not isinstance(drift[key], str):
                    raise CannotCheck(
                        f"status payload entry {row['name']} has a drift {key} "
                        "that is not text"
                    )


def code_span(value):
    """A one-line Markdown code span that survives embedded backticks."""
    text = " ".join(value.splitlines())
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * (longest + 1)
    pad = (
        " "
        if text.strip() and (text[:1] in ("`", " ") or text[-1:] in ("`", " "))
        else ""
    )
    return f"{fence}{pad}{text}{pad}{fence}"


def newest(issues):
    if not issues:
        return None
    return max(issues, key=lambda item: item["number"])


def newest_open(issues):
    return newest([item for item in issues if item["state"] == "open"])


def split_drifts(row, name, expected_drift):
    """The reported drifts, split into undeclared and declared expected."""
    declared = declared_fields(name, expected_drift)
    undeclared, expected = [], []
    for drift in row["drifts"] if row is not None else []:
        if drift["field"] in declared:
            expected.append(drift)
        else:
            undeclared.append(drift)
    return undeclared, expected


def render_body(name, drifts, run_url, expected=()):
    """The stable issue body: sorted fields and one volatile run line."""
    lines = [
        f"<!-- fullsend drift: {name} -->",
        "",
        f"`{name}` no longer matches its fullsend manifest declaration.",
        "The drifted fields are listed below, sorted by name.",
        "",
    ]
    for drift in sorted(
        drifts, key=lambda d: (d["field"], d["expected"], d["actual"])
    ):
        lines.append(f"- {code_span(drift['field'])}")
        lines.append(f"  - expected: {code_span(drift['expected'])}")
        lines.append(f"  - actual: {code_span(drift['actual'])}")
    if expected:
        names = ", ".join(code_span(field) for field in sorted(expected))
        lines.extend(
            [
                "",
                "Expected drift, not tracked here "
                f"(`expected-drift.yaml` beside the manifest): {names}.",
            ]
        )
    lines.extend(["", f"Observed by: {run_url}"])
    return "\n".join(lines) + "\n"


def record(name, action, issue, body):
    return {
        "repo": name,
        "action": action,
        "issue": issue,
        "title": title_for(name),
        "body": body,
    }


def build_report(manifest_text, payload_text, run_url, issues, expected_drift=None):
    """One record per repository, decided from the manifest, payload and issues."""
    doc = parse_manifest(manifest_text, "the manifest")
    rows, _doc_extra = parse_payload(payload_text)
    declared = declared_entries(doc, "the manifest")
    attach_rows(rows, declared, "the manifest")
    grouped = parse_issues(issues)

    rows_by_key = index_rows(rows)
    require_text_drifts(rows)
    records = []
    for key in sorted(set(rows_by_key) | set(grouped)):
        row = rows_by_key.get(key)
        repo_issues = grouped.get(key, [])
        name = row["name"] if row is not None else newest(repo_issues)["repo"]
        if row is not None and row["error"]:
            records.append(record(name, "none", None, None))
            continue
        if row is not None and row["config_compatibility"] in (
            "incompatible",
            "unknown",
        ):
            # The release cannot read this configuration, so the payload is
            # not evidence either way: leave any open issue alone.
            records.append(record(name, "none", None, None))
            continue
        drifts, declared = split_drifts(row, name, expected_drift)
        if drifts:
            body = render_body(name, drifts, run_url, [d["field"] for d in declared])
            open_issue = newest_open(repo_issues)
            if open_issue is not None:
                records.append(record(name, "update", open_issue["number"], body))
            elif repo_issues:
                latest = newest(repo_issues)
                records.append(record(name, "reopen", latest["number"], body))
            else:
                records.append(record(name, "open", None, body))
        else:
            open_issue = newest_open(repo_issues)
            if row is not None and open_issue is not None:
                records.append(record(name, "close", open_issue["number"], None))
            else:
                records.append(record(name, "none", None, None))
    return records


def main(argv):
    parser = argparse.ArgumentParser(
        description="Decide the nightly drift issues for one manifest."
    )
    parser.add_argument("--manifest", required=True, help="the manifest")
    parser.add_argument("--json", required=True, help="the repos status --json output")
    parser.add_argument(
        "--run-url", required=True, help="the run that observed the status"
    )
    parser.add_argument(
        "--issues", required=True, help="JSON file of the existing drift issues"
    )
    args = parser.parse_args(argv)

    try:
        manifest_text = read_text(args.manifest, "the manifest")
        payload_text = read_text(args.json, "the status payload")
        issues_text = read_text(args.issues, "the existing issues")
        try:
            issues = json.loads(issues_text)
        except json.JSONDecodeError as exc:
            raise CannotCheck(f"the existing issues do not parse as JSON: {exc}")
        records = build_report(manifest_text, payload_text, args.run_url, issues)
    except CannotCheck as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_CANNOT_CHECK

    print(json.dumps({"records": records}, indent=2))
    return EXIT_DECIDED


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
