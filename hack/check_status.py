#!/usr/bin/env python3
"""Decide whether one manifest change leaves a repository worse.

Given the head manifest, the base manifest (or an explicit "new file" marker),
and the `fullsend repos status --json` payload for the head manifest, this
prints a table, notes, problem lines and a verdict, and exits 0 (pass),
1 (fail) or 2 (could not check).

usage:
  check_status.py --manifest HEAD --json STATUS --base BASE
  check_status.py --manifest HEAD --json STATUS --base-absent

Repos are judged one entry at a time. Drift blocks only for an entry whose
declaration changed. A repository is new when no base declaration covers it,
by name or by glob (or there is no base); a new entry is exempt from
not-installed and error, because its first install is the apply that follows
the merge.

These changes are repaired by apply, so drift while they change is reported
and does not block:

  fullsend_ref, agent_runner_tags, control_runner_tags, runner_tags
  config.inference.project, config.inference.wif_provider
  a repo entry's config.tracker and config.create_issues
  an agents entry differing only in enabled, runtime, model, effort,
  subagents or trigger (the switch and its tuning), or, for the review
  agent, in REVIEW_FINDING_SEVERITY_THRESHOLD under harness.env.runner or
  harness.env.sandbox

Drift on a new entry blocks unless the entry is also not installed and every
drifted field is one a first install creates for its forge: GitLab's
protected-ref-pipeline, and no GitHub field today, because everything GitHub
reports before an install is drift an install will not repair. Comments,
formatting and key order are not a change: both revisions are compared as
parsed documents.

`classify` also takes `expected_drift`: the fields a reviewed
`expected-drift.yaml` declares structural for a repository, as
`{repository name: [field, ...]}`. A declared field is reported in a note and
never blocks. Mixed drift still fails, and its problem names only the fields
that are not declared. Field names match exactly, as `repos status --json`
reports them, so a near miss still reports.

Assumed status payload (internal/repos/status.go, pinned release):

  {
    "repos": [{
      "owner": "konflux-ci", "repo": "build-service", "forge": "github",
      "installed": true,
      "current_ref": "...", "expected_ref": "...",
      "mint_url": "...", "expected_mint_url": "...", "region": "...",
      "drifts": [{"field": "...", "expected": "...", "actual": "...",
                  "detail": "..."}],
      "error": "...",
      "config_compatibility": "...",
      "config_compatibility_reason": "...", "config_schema_ref": "...",
      "gitlab_roles_ready": true, "gitlab_roles_partial": false,
      "gitlab_role_diagnostics": ["..."],
      "gitlab_service_accounts": [{"..."}],
      "gitlab_trigger_account": {"..."}, "gitlab_webhook": {"..."},
      "gitlab_unrelated_ci_work": ["..."]
    }],
    "summary": {"total": 0, "installed": 0, "not_installed": 0,
                "drifted": 0, "errored": 0},
    "warnings": ["..."]
  }

This check judges repos[].owner, repo, installed, error, drifts[].field and
config_compatibility; each drift's expected and actual are carried for the
drift report, and config_compatibility_reason explains an incompatible or
unknown result. Every other field is carried untouched: row fields such as
config_schema_ref and the forge-specific blocks ride in each row's `extra`,
and the payload-level fields such as summary and warnings ride in the `extra`
returned alongside the rows, so a consumer can display them without editing
this parser. A payload that is
not JSON, omits a declared repo, mentions an undeclared repo, carries a drift
without a field, or carries a known field this check cannot read cannot be
checked.

Exit status: 0 pass, 1 fail, 2 could not check. On 2 no verdict is printed.
"""

import argparse
import fnmatch
import json
import sys
from typing import NamedTuple

import yaml

EXIT_PASS = 0
EXIT_FAIL = 1
EXIT_CANNOT_CHECK = 2

FORGES = ("github", "gitlab")

# The row fields this check reads. Everything else is carried in `extra`.
KNOWN = frozenset(
    {
        "owner",
        "repo",
        "installed",
        "error",
        "drifts",
        "config_compatibility",
        "config_compatibility_reason",
    }
)
CONFIG_COMPATIBILITY = ("compatible", "incompatible", "unknown")

# The payload-level fields this check reads. Everything else it carries.
DOC_KNOWN = frozenset({"repos"})

# Fields apply rewrites, so a change to one of them does not block drift.
REPAIRED_FIELDS = (
    "fullsend_ref",
    "agent_runner_tags",
    "control_runner_tags",
    "runner_tags",
)
REPAIRED_CONFIG_FIELDS = ("tracker", "create_issues")
REPAIRED_INFERENCE_FIELDS = ("project", "wif_provider")
AGENT_TUNING_FIELDS = (
    "enabled",
    "runtime",
    "model",
    "effort",
    "subagents",
    "trigger",
)

# The review agent's severity threshold is a documented per-agent tuning
# variable, so adding or changing it is the same routine edit as the switch.
REVIEW_AGENT = "review"
REVIEW_SEVERITY_THRESHOLD = "REVIEW_FINDING_SEVERITY_THRESHOLD"

# Drift fields that a first install creates, by forge (ADR 0024). Only GitLab
# has one: `protected-ref-pipeline`, where install mints the poller before it
# can grant access. No GitHub field exists only because of an install; every
# drift GitHub reports before one is drift install will not repair, so a
# GitHub entry gets no exemption.
FIRST_INSTALL_FIELDS = {
    "gitlab": ("protected-ref-pipeline",),
}


class CannotCheck(Exception):
    """An input this classifier cannot judge. Always exit 2, never a pass."""


class Report(NamedTuple):
    """What the classifier returns: the table rows, notes, problems, verdict."""

    table: list
    notes: list
    problems: list

    @property
    def verdict(self):
        return "fail" if self.problems else "pass"

    @property
    def exit_status(self):
        return EXIT_FAIL if self.problems else EXIT_PASS


def parse_manifest(text, label):
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise CannotCheck(f"{label} does not parse as YAML: {exc}")
    if not isinstance(doc, dict):
        raise CannotCheck(f"{label} is not a YAML mapping")
    return doc


def declared_entries(doc, label):
    """Map each declared entry name to its forge and entry mapping."""
    entries = {}
    for forge in FORGES:
        section = doc.get(forge)
        if section is None:
            continue
        if not isinstance(section, dict):
            raise CannotCheck(f"{label}: {forge} is not a mapping")
        repos = section.get("repos")
        if repos is None:
            continue
        if not isinstance(repos, list):
            raise CannotCheck(f"{label}: {forge}.repos is not a list")
        for entry in repos:
            name = entry.get("name") if isinstance(entry, dict) else None
            if not isinstance(name, str) or not name:
                raise CannotCheck(
                    f"{label}: {forge}.repos has an entry without a name"
                )
            if name in entries:
                raise CannotCheck(f"{label} declares {name} more than once")
            entries[name] = (forge, entry)
    return entries


def parse_payload(text):
    """Judge the known fields and carry the rest untouched.

    Returns (rows, extra): rows is one dict per repository; extra carries the
    payload-level fields this check does not judge.
    """
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as exc:
        raise CannotCheck(f"the status payload does not parse as JSON: {exc}")
    if not isinstance(doc, dict) or not isinstance(doc.get("repos"), list):
        raise CannotCheck("the status payload has no repos list")
    rows = []
    for index, row in enumerate(doc["repos"]):
        if not isinstance(row, dict):
            raise CannotCheck(f"status payload entry {index} is not an object")
        owner = row.get("owner")
        repo = row.get("repo")
        if not (
            isinstance(owner, str)
            and owner
            and isinstance(repo, str)
            and repo
        ):
            raise CannotCheck(f"status payload entry {index} names no repository")
        name = f"{owner}/{repo}"
        installed = row.get("installed")
        if not isinstance(installed, bool):
            raise CannotCheck(f"status payload entry {name} has no installed state")
        error = row.get("error", "")
        if not isinstance(error, str):
            raise CannotCheck(
                f"status payload entry {name} has an error that is not text"
            )
        if "config_compatibility" in row:
            compatibility = row["config_compatibility"]
            if not isinstance(compatibility, str):
                raise CannotCheck(
                    f"status payload entry {name} has a config compatibility "
                    "that is not text"
                )
            if compatibility not in CONFIG_COMPATIBILITY:
                raise CannotCheck(
                    f"status payload entry {name} has config compatibility "
                    f"{compatibility!r}, which this check cannot read"
                )
        else:
            compatibility = ""
        compatibility_reason = row.get("config_compatibility_reason", "")
        if not isinstance(compatibility_reason, str):
            raise CannotCheck(
                f"status payload entry {name} has a config compatibility "
                "reason that is not text"
            )
        drifts = row.get("drifts")
        if drifts is None:
            drifts = []
        if not isinstance(drifts, list):
            raise CannotCheck(
                f"status payload entry {name} has a drifts value that is not a list"
            )
        reported = []
        for drift in drifts:
            field = drift.get("field") if isinstance(drift, dict) else None
            if not isinstance(field, str) or not field:
                raise CannotCheck(
                    f"status payload entry {name} has drift without a field"
                )
            entry = {"field": field}
            for key in ("expected", "actual"):
                value = drift.get(key, "")
                entry[key] = "" if value is None else value
            reported.append(entry)
        rows.append(
            {
                "name": name,
                "installed": installed,
                "error": error,
                "fields": [entry["field"] for entry in reported],
                "drifts": reported,
                "config_compatibility": compatibility,
                "config_compatibility_reason": compatibility_reason,
                "extra": {
                    key: value for key, value in row.items() if key not in KNOWN
                },
            }
        )
    doc_extra = {k: v for k, v in doc.items() if k not in DOC_KNOWN}
    return rows, doc_extra


def name_matches(pattern, name):
    """Match a declared entry name the way fullsend does: `*` stops at `/`."""
    pattern = pattern.lower()
    name = name.lower()
    if pattern == name:
        return True
    if not any(char in pattern for char in "*?["):
        return False
    pattern_parts = pattern.split("/")
    name_parts = name.split("/")
    return len(pattern_parts) == len(name_parts) and all(
        fnmatch.fnmatchcase(other, part)
        for part, other in zip(pattern_parts, name_parts)
    )


def match_entry(name, entries, label):
    """The one declared entry covering a concrete repository, or None."""
    owners = [key for key in entries if name_matches(key, name)]
    if len(owners) > 1:
        raise CannotCheck(
            f"{label} declares {name} more than once: {', '.join(sorted(owners))}"
        )
    return owners[0] if owners else None


def attach_rows(rows, declared, label):
    """Match every payload row to one declared entry and return the pairs."""
    pairs = []
    covered = set()
    for row in rows:
        entry = match_entry(row["name"], declared, label)
        if entry is None:
            raise CannotCheck(
                f"the status payload mentions {row['name']}, which {label} "
                "does not declare"
            )
        pairs.append((row, entry))
        covered.add(entry)
    missing = sorted(name for name in declared if name not in covered)
    if missing:
        raise CannotCheck(
            "the status payload does not mention "
            + ", ".join(missing)
            + f", which {label} declares"
        )
    return pairs


def drop_if_empty(mapping, key):
    if isinstance(mapping.get(key), dict) and not mapping[key]:
        del mapping[key]


def scrub_review_harness(harness):
    """Drop the review agent's severity threshold and the empty maps it leaves.

    The threshold sits under harness.env.runner and harness.env.sandbox; an
    edit that only adds it leaves otherwise empty maps, which must compare
    equal to no block at all. Every other harness field still counts.
    """
    harness = dict(harness)
    env = harness.get("env")
    if isinstance(env, dict):
        env = dict(env)
        for scope in ("runner", "sandbox"):
            block = env.get(scope)
            if not isinstance(block, dict):
                continue
            env[scope] = {
                key: value
                for key, value in block.items()
                if key != REVIEW_SEVERITY_THRESHOLD
            }
            drop_if_empty(env, scope)
        harness["env"] = env
        drop_if_empty(harness, "env")
    return harness


def scrub_agent(agent):
    if not isinstance(agent, dict):
        return agent
    agent = {
        key: value for key, value in agent.items() if key not in AGENT_TUNING_FIELDS
    }
    name = agent.get("name")
    harness = agent.get("harness")
    if (
        isinstance(name, str)
        and name.lower() == REVIEW_AGENT
        and isinstance(harness, dict)
    ):
        agent["harness"] = scrub_review_harness(harness)
        drop_if_empty(agent, "harness")
    return agent


def scrub_config(config, per_repo=True):
    if not isinstance(config, dict):
        return config
    config = dict(config)
    if per_repo:
        config = {
            key: value
            for key, value in config.items()
            if key not in REPAIRED_CONFIG_FIELDS
        }
    inference = config.get("inference")
    if isinstance(inference, dict):
        config["inference"] = {
            key: value
            for key, value in inference.items()
            if key not in REPAIRED_INFERENCE_FIELDS
        }
        drop_if_empty(config, "inference")
    agents = config.get("agents")
    if isinstance(agents, list):
        config["agents"] = [scrub_agent(agent) for agent in agents]
    return config


def entry_document(doc, forge, entry):
    """The entry's forge section holding only that entry, plus defaults."""
    section = dict(doc.get(forge) or {})
    for key in REPAIRED_FIELDS:
        section.pop(key, None)
    entry = dict(entry)
    for key in REPAIRED_FIELDS:
        entry.pop(key, None)
    return {"defaults": doc.get("defaults"), forge: dict(section, repos=[entry])}


def declaration(doc, forge, entry):
    """One entry's declaration with the fields apply repairs removed.

    Tracker and create-issues are per-repo blocks, so only the entry's own
    config is scrubbed for them. Inference project/WIF and agent tuning apply
    at whichever layer declares them, so the section and defaults layers are
    scrubbed for those too. A removed block leaves no empty config behind.
    """
    document = entry_document(doc, forge, entry)
    section = document[forge]
    if "config" in section:
        section["config"] = scrub_config(section["config"], per_repo=False)
        drop_if_empty(section, "config")
    defaults = document["defaults"]
    if isinstance(defaults, dict):
        if "config" in defaults:
            defaults = dict(defaults)
            defaults["config"] = scrub_config(defaults["config"], per_repo=False)
            drop_if_empty(defaults, "config")
        document["defaults"] = defaults or None
    entry = section["repos"][0]
    if "config" in entry:
        entry["config"] = scrub_config(entry["config"])
        drop_if_empty(entry, "config")
    return document


def same_document(first, second):
    try:
        return yaml.safe_dump(first, sort_keys=True) == yaml.safe_dump(
            second, sort_keys=True
        )
    except yaml.YAMLError as exc:
        raise CannotCheck(f"a manifest declaration cannot be compared: {exc}")


def state_of(row):
    if row["error"]:
        return "error"
    if not row["installed"]:
        return "not installed"
    return "installed"


def first_install_drift_only(fields, forge):
    allowed = FIRST_INSTALL_FIELDS.get(forge, ())
    return all(field in allowed for field in fields)


def declared_fields(name, expected_drift):
    """The field names a reviewed declaration gives one concrete repository."""
    if not expected_drift:
        return set()
    fields = expected_drift.get(name)
    if fields is None:
        for key, value in expected_drift.items():
            if key.lower() == name.lower():
                fields = value
                break
    return set(fields or ())


def classify(head_text, base_text, payload_text, expected_drift=None):
    """Classify one change and return the report the CLI prints.

    base_text is None for a manifest new in this change. expected_drift maps a
    repository name to the drift fields its reviewed file declares structural.
    Raises CannotCheck when an input cannot be judged.
    """
    head = parse_manifest(head_text, "the head manifest")
    base = None if base_text is None else parse_manifest(base_text, "the base manifest")
    rows, _doc_extra = parse_payload(payload_text)
    declared = declared_entries(head, "the head manifest")
    base_entries = (
        declared_entries(base, "the base manifest") if base is not None else {}
    )
    pairs = attach_rows(rows, declared, "the head manifest")

    table = []
    notes = []
    problems = []
    for row, entry_name in pairs:
        name = row["name"]
        if row["config_compatibility"] == "unknown":
            reason = " ".join(row["config_compatibility_reason"].split())
            raise CannotCheck(
                f"config compatibility is unknown for {name}"
                + (f": {reason}" if reason else "")
                + "; the release and the manifest come from the same ref, so "
                "this is a schema disagreement, not a repository problem, and "
                "the change cannot be judged"
            )
        forge, entry = declared[entry_name]
        table.append((name, state_of(row), ", ".join(row["fields"]) or "-"))

        base_entry_name = (
            match_entry(name, base_entries, "the base manifest")
            if base is not None
            else None
        )
        is_new = base_entry_name is None
        if is_new:
            raw_changed = scrubbed_changed = True
        else:
            base_forge, base_entry = base_entries[base_entry_name]
            raw_changed = not same_document(
                entry_document(base, base_forge, base_entry),
                entry_document(head, forge, entry),
            )
            scrubbed_changed = not same_document(
                declaration(base, base_forge, base_entry),
                declaration(head, forge, entry),
            )

        if row["config_compatibility"] == "incompatible":
            reason = " ".join(row["config_compatibility_reason"].split())
            problems.append(
                f"problem: {name} cannot read its installed config"
                + (f": {reason}" if reason else "")
            )

        if row["error"]:
            line = row["error"].splitlines()[0]
            if is_new:
                notes.append(
                    f"note: {name} is new in this manifest and errored; reported, "
                    f"not blocking: {line}"
                )
            else:
                problems.append(f"problem: {name} errored: {line}")
        elif not row["installed"]:
            if is_new:
                notes.append(
                    f"note: {name} is new in this manifest; its first install is "
                    "the apply that follows"
                )
            else:
                problems.append(f"problem: {name} is not installed")

        expected = declared_fields(name, expected_drift)
        undeclared = [field for field in row["fields"] if field not in expected]
        declared_here = [field for field in row["fields"] if field in expected]
        if declared_here:
            notes.append(
                f"note: {name} has drift on fields declared expected; reported, "
                f"not blocking: {', '.join(declared_here)}"
            )
        fields = ", ".join(undeclared)
        if undeclared:
            if (
                is_new
                and not row["installed"]
                and first_install_drift_only(undeclared, forge)
            ):
                notes.append(
                    f"note: {name} has drifted on fields its first install creates; "
                    f"reported, not blocking: {fields}"
                )
            elif not raw_changed:
                notes.append(
                    f"note: {name} has drift but its declaration did not change; "
                    f"not blocking: {fields}"
                )
            elif not scrubbed_changed:
                notes.append(
                    f"note: {name} has drifted while only fields apply repairs "
                    f"changed; reported, not blocking: {fields}"
                )
            elif is_new:
                problems.append(
                    f"problem: {name} has drifted: {fields} (the entry is new and "
                    "the drift is not one its first install creates)"
                )
            else:
                problems.append(
                    f"problem: {name} has drifted: {fields} (the entry's "
                    "declaration changed)"
                )
    return Report(table, notes, problems)


def render(manifest_path, report):
    print(f"manifest: {manifest_path}")
    print(f"{'repo':<44} {'state':<14} drift")
    for name, state, drift in report.table:
        print(f"{name:<44} {state:<14} {drift}")
    for note in report.notes:
        print(note)
    for problem in report.problems:
        print(problem)
    print(f"verdict: {report.verdict}")


def read_text(path, label):
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read()
    except OSError as exc:
        raise CannotCheck(f"cannot read {label} {path}: {exc}")


def main(argv):
    parser = argparse.ArgumentParser(
        description="Classify one manifest change against repos status --json."
    )
    parser.add_argument("--manifest", required=True, help="the head manifest")
    parser.add_argument("--json", required=True, help="the repos status --json output")
    base = parser.add_mutually_exclusive_group(required=True)
    base.add_argument("--base", help="the base manifest")
    base.add_argument(
        "--base-absent",
        action="store_true",
        help="the manifest is new in this change",
    )
    args = parser.parse_args(argv)

    try:
        head_text = read_text(args.manifest, "the head manifest")
        base_text = (
            None if args.base_absent else read_text(args.base, "the base manifest")
        )
        payload_text = read_text(args.json, "the status payload")
        report = classify(head_text, base_text, payload_text)
    except CannotCheck as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_CANNOT_CHECK

    render(args.manifest, report)
    return report.exit_status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
