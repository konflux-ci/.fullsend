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
declaration changed. An entry is new when the base does not declare it (or the
base does not exist); a new entry is exempt from not-installed and error,
because its first install is the apply that follows the merge.

These changes are repaired by apply, so drift while they change is reported
and does not block:

  fullsend_ref, agent_runner_tags, control_runner_tags, runner_tags
  config.inference.project, config.inference.wif_provider
  config.tracker, config.create_issues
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
      "config_compatibility": "...", "gitlab_roles_*": "..."
    }],
    "summary": {"total": 0, "installed": 0, "not_installed": 0,
                "drifted": 0, "errored": 0},
    "warnings": ["..."]
  }

Only repos[].owner, repo, installed, error and drifts[].field are read;
every other field, including summary and the forge-specific blocks, is
ignored. A payload that is not JSON, omits a declared repo, mentions an
undeclared repo, or carries a drift without a field cannot be checked.

Exit status: 0 pass, 1 fail, 2 could not check. On 2 no verdict is printed.
"""

import argparse
import fnmatch
import json
import sys

import yaml

EXIT_PASS = 0
EXIT_FAIL = 1
EXIT_CANNOT_CHECK = 2

FORGES = ("github", "gitlab")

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
            if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
                raise CannotCheck(f"{label}: {forge}.repos has an entry without a name")
            name = entry["name"]
            if not name:
                raise CannotCheck(f"{label}: {forge}.repos has an entry without a name")
            if name in entries:
                raise CannotCheck(f"{label} declares {name} more than once")
            entries[name] = (forge, entry)
    return entries


def parse_payload(text):
    """Read only the status fields this check judges, failing closed on the rest."""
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
        if not isinstance(owner, str) or not owner:
            raise CannotCheck(f"status payload entry {index} names no repository")
        if not isinstance(repo, str) or not repo:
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
        drifts = row.get("drifts")
        if drifts is None:
            drifts = []
        if not isinstance(drifts, list):
            raise CannotCheck(
                f"status payload entry {name} has a drifts value that is not a list"
            )
        fields = []
        for drift in drifts:
            if not isinstance(drift, dict) or not isinstance(drift.get("field"), str):
                raise CannotCheck(
                    f"status payload entry {name} has drift without a field"
                )
            if not drift["field"]:
                raise CannotCheck(
                    f"status payload entry {name} has drift without a field"
                )
            fields.append(drift["field"])
        rows.append(
            {"name": name, "installed": installed, "error": error, "fields": fields}
        )
    return rows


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


def attach_rows(rows, declared, label):
    """Match every payload row to exactly one declared entry, and back."""
    matched = {}
    for row in rows:
        owners = [name for name in declared if name_matches(name, row["name"])]
        if not owners:
            raise CannotCheck(
                f"the status payload mentions {row['name']}, which {label} "
                "does not declare"
            )
        if len(owners) > 1:
            raise CannotCheck(
                f"the status payload entry {row['name']} matches more than one "
                f"declared entry: {', '.join(sorted(owners))}"
            )
        row["entry"] = owners[0]
        matched.setdefault(owners[0], []).append(row)
    missing = sorted(name for name in declared if name not in matched)
    if missing:
        raise CannotCheck(
            "the status payload does not mention "
            + ", ".join(missing)
            + f", which {label} declares"
        )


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
            block = {
                key: value
                for key, value in block.items()
                if key != REVIEW_SEVERITY_THRESHOLD
            }
            if block:
                env[scope] = block
            else:
                del env[scope]
        if env:
            harness["env"] = env
        else:
            del harness["env"]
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
        harness = scrub_review_harness(harness)
        if harness:
            agent["harness"] = harness
        else:
            del agent["harness"]
    return agent


def scrub_config(config):
    if not isinstance(config, dict):
        return config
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
    agents = config.get("agents")
    if isinstance(agents, list):
        config["agents"] = [scrub_agent(agent) for agent in agents]
    return config


def declaration(doc, forge, entry):
    """One entry's declaration with repaired fields removed.

    It is the entry's forge section holding only that entry, plus defaults, so
    two revisions compare as parsed documents rather than text.
    """
    section = doc.get(forge) or {}
    if not isinstance(section, dict):
        return None
    section = dict(section)
    for key in REPAIRED_FIELDS:
        section.pop(key, None)
    if "config" in section:
        section["config"] = scrub_config(section["config"])

    entry = dict(entry)
    for key in REPAIRED_FIELDS:
        entry.pop(key, None)
    if "config" in entry:
        entry["config"] = scrub_config(entry["config"])

    defaults = doc.get("defaults")
    if isinstance(defaults, dict):
        defaults = dict(defaults)
        if "config" in defaults:
            defaults["config"] = scrub_config(defaults["config"])

    return {"defaults": defaults, forge: dict(section, repos=[entry])}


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


def classify(head_text, base_text, payload_text):
    """Classify one change. Returns (rows, notes, problems).

    base_text is None for a manifest new in this change.
    Raises CannotCheck when an input cannot be judged.
    """
    head = parse_manifest(head_text, "the head manifest")
    base = None if base_text is None else parse_manifest(base_text, "the base manifest")
    rows = parse_payload(payload_text)
    declared = declared_entries(head, "the head manifest")
    base_entries = (
        declared_entries(base, "the base manifest") if base is not None else {}
    )
    attach_rows(rows, declared, "the head manifest")

    rendered = []
    notes = []
    problems = []
    for row in rows:
        name = row["name"]
        entry_name = row["entry"]
        forge, entry = declared[entry_name]
        rendered.append((name, state_of(row), ", ".join(row["fields"]) or "-"))

        is_new = entry_name not in base_entries
        if is_new:
            raw_changed = scrubbed_changed = True
        else:
            base_forge, base_entry = base_entries[entry_name]
            raw_changed = not same_document(
                raw_declaration(base, base_forge, base_entry),
                raw_declaration(head, forge, entry),
            )
            scrubbed_changed = not same_document(
                declaration(base, base_forge, base_entry),
                declaration(head, forge, entry),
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

        fields = ", ".join(row["fields"])
        if row["fields"]:
            if (
                is_new
                and not row["installed"]
                and first_install_drift_only(row["fields"], forge)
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
    return rendered, notes, problems


def raw_declaration(doc, forge, entry):
    """The same shape as declaration() without removing repaired fields."""
    section = doc.get(forge) or {}
    if not isinstance(section, dict):
        return None
    section = dict(section)
    defaults = doc.get("defaults")
    return {"defaults": defaults, forge: dict(section, repos=[dict(entry)])}


def render(manifest_path, rendered, notes, problems):
    print(f"manifest: {manifest_path}")
    print(f"{'repo':<44} {'state':<14} drift")
    for name, state, drift in rendered:
        print(f"{name:<44} {state:<14} {drift}")
    for note in notes:
        print(note)
    for problem in problems:
        print(problem)
    if problems:
        print("verdict: fail")
    else:
        print("verdict: pass")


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
        rendered, notes, problems = classify(head_text, base_text, payload_text)
    except CannotCheck as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_CANNOT_CHECK

    render(args.manifest, rendered, notes, problems)
    return EXIT_FAIL if problems else EXIT_PASS


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
