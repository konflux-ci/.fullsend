"""Classify a fleet review: two render sets in, per-repository verdicts out.

`fleet.py review BASE HEAD` asks one of two questions, and which one it asks
is decided by the diff, not by the caller:

  pin bump       the CLIs vary, the manifests are held constant.
                 Does the new release behave differently on our config?
  config change  the manifests vary, the pinned CLI is held constant.
                 What does this do to the fleet, and does it still work?

`detect_axis` reads the two parsed manifest sets and reports which axis the
change is on. `touched` reuses `plan_apply` for the repositories a manifest
change declares, and adds the repositories a manifest-wide setting (the pin,
the mint URL, inference) would re-render. `classify` is the classifier: two
render sets in, `same` / `changes` / `breaks` out, plus the pin-only
additional verdicts `regression` / `repaired` / `both-fail`.

A render set is the deliverable `fleet.py preview` would print for one side:
`parsed` says the manifest was valid at that side's pin, `ok` says the render,
pins and fix-up completed, and `files` maps every path whose bytes differ from
the repository's default branch to its resulting text. The classifier itself
still reaches no forge, no network connection and no clone, so it is tested
from the rules, not from itself.

The pull-request comment is not a render set. `compose_comment` writes it from
two things a job already has: the `status-gate` artifact (the `repos status
--json` payload and table the gate published) and the findings `fleet health`
printed. Producing those inputs is the driver's work and does read a forge and
a network connection -- `health` asks each repository's contents API -- but it
still reads no clone; nothing here renders a revision a second time.
"""

from __future__ import annotations

import json
import os
import re
from typing import NamedTuple

import check_shim_policy
import check_status
import drift_report
import plan_apply

AXIS_PIN = "pin"
AXIS_CONFIG = "config"

VERDICT_SAME = "same"
VERDICT_CHANGES = "changes"
VERDICT_BREAKS = "breaks"
VERDICT_CANNOT_CHECK = "could-not-check"

EXTRA_REGRESSION = "regression"
EXTRA_REPAIRED = "repaired"
EXTRA_BOTH_FAIL = "both-fail"


class CannotReview(Exception):
    """A revision this review will not judge. Always exit 2, never a report."""


class RenderSet(NamedTuple):
    """What one side of a review would deliver, and whether it rendered.

    `checked` is False when the side could not be attempted at all -- a clone,
    an authentication or a toolchain failure. That is the degraded state, not
    a verdict about the change, so the classifier reports it as such.
    """

    parsed: bool
    ok: bool
    files: dict
    error: str = ""
    removals: tuple = ()
    checked: bool = True


class RepoVerdict(NamedTuple):
    """One repository's verdict, plus the pin-only second axis."""

    verdict: str
    extra: str | None
    needs_newer_ref: bool
    detail: str = ""


class Touch(NamedTuple):
    """One repository the change touches, and where each side declares it."""

    name: str
    change: str
    manifest: str | None
    manifest_before: str | None


def _manifest_ref(doc, label):
    github = doc.get("github") if isinstance(doc, dict) else None
    ref = github.get("fullsend_ref") if isinstance(github, dict) else None
    if not isinstance(ref, str) or not ref or ref == "none":
        raise CannotReview(f"{label}: github.fullsend_ref is missing")
    return ref


def manifest_refs(docs):
    """The pin each manifest names, or CannotReview when one names none."""
    if not docs:
        raise CannotReview("the revision holds no manifest")
    return {label: _manifest_ref(doc, label) for label, doc in docs.items()}


def agreed_ref(docs):
    """The one pin a revision's manifests agree on."""
    refs = manifest_refs(docs)
    values = set(refs.values())
    if len(values) != 1:
        named = ", ".join(f"{path}={ref}" for path, ref in sorted(refs.items()))
        raise CannotReview(f"the manifests disagree on fullsend_ref: {named}")
    return values.pop()


def detect_axis(base_docs, head_docs):
    """Whether the change moved `github.fullsend_ref` or the manifests."""
    base = manifest_refs(base_docs)
    head = manifest_refs(head_docs)
    for path in set(base) & set(head):
        if base[path] != head[path]:
            return AXIS_PIN
    shared = set(base.values()) & set(head.values())
    for path in set(base) ^ set(head):
        ref = base.get(path) or head.get(path)
        if ref not in shared:
            return AXIS_PIN
    return AXIS_CONFIG


def touched(
    base_docs, head_docs, base_policies=None, head_policies=None
):
    """The repositories a change touches, from `plan_apply` plus sidecars.

    `plan_apply` attributes a declaration change to one repository and a move,
    addition or removal to the repository it names. A manifest-wide setting it
    deliberately leaves to the apply job -- the pin, the mint URL, inference --
    is attributed here to every repository that manifest still declares. A
    changed `shim-policy.yaml` entry is attributed to the repository it names,
    even when `repos.yaml` did not move.
    """
    try:
        plan = plan_apply.build_plan(base_docs, head_docs)
        base = plan_apply.declared_entries(base_docs)
        head = plan_apply.declared_entries(head_docs)
    except plan_apply.CannotPlan as exc:
        raise CannotReview(str(exc)) from exc
    records = {record["name"]: record for record in plan["repositories"]}
    touches = []
    for name in sorted(set(base) | set(head)):
        record = records.get(name)
        if record is not None:
            touches.append(
                Touch(
                    name,
                    record["change"],
                    record.get("manifest"),
                    record.get("manifest_before"),
                )
            )
            continue
        before = base.get(name)
        after = head.get(name)
        if before is not None and after is not None:
            if before.settings != after.settings:
                touches.append(
                    Touch(name, "settings", after.manifest, before.manifest)
                )
    known = {touch.name for touch in touches}
    base_policy = _policy_entries(base_policies or {})
    head_policy = _policy_entries(head_policies or {})
    for manifest, name, managed_file in sorted(
        set(base_policy) | set(head_policy)
    ):
        if name in known:
            continue
        key = (manifest, name, managed_file)
        if base_policy.get(key) == head_policy.get(key):
            continue
        before = base.get(name)
        after = head.get(name)
        if after is not None:
            touches.append(
                Touch(
                    name,
                    "policy",
                    after.manifest,
                    before.manifest if before is not None else None,
                )
            )
        elif before is not None:
            touches.append(Touch(name, "removed", None, before.manifest))
        else:
            raise CannotReview(
                f"{manifest}: shim-policy names {name}, which neither "
                "revision declares"
            )
        known.add(name)
    return touches


def _policy_entries(policies):
    """Parsed `(manifest, repository)` policy entries, or CannotReview."""
    entries = {}
    for manifest, text in policies.items():
        if text is None:
            continue
        doc, problems = check_shim_policy.parse_policy(text)
        if doc is None or problems:
            raise CannotReview(
                f"{manifest}: shim-policy "
                + "; ".join(problems or ["is not a policy document"])
            )
        for entry in doc.get("repos") or []:
            name = entry.get("name") if isinstance(entry, dict) else None
            if not isinstance(name, str) or not name:
                raise CannotReview(
                    f"{manifest}: a shim-policy entry has no name"
                )
            managed_file = entry.get("file") if isinstance(entry, dict) else None
            if not isinstance(managed_file, str) or not managed_file:
                raise CannotReview(
                    f"{manifest}: shim-policy entry for {name} names no file"
                )
            # A repository may have one entry per managed file; keying by
            # name alone would let a later file overwrite an earlier one.
            entries[(manifest, name, managed_file)] = entry
    return entries


def _settings_without_pin(doc):
    if not isinstance(doc, dict):
        return doc
    copy = dict(doc)
    for forge in ("github", "gitlab"):
        section = copy.get(forge)
        if isinstance(section, dict):
            section = dict(section)
            section.pop("fullsend_ref", None)
            copy[forge] = section
    return copy


def other_settings_changed(base_docs, head_docs):
    """Whether a manifest-wide setting other than the pin changed."""
    return any(
        _settings_without_pin(base_docs[path])
        != _settings_without_pin(head_docs[path])
        for path in set(base_docs) & set(head_docs)
    )


def _changed_files(base, head):
    changed = {
        path
        for path in set(base.files) | set(head.files)
        if base.files.get(path) != head.files.get(path)
    }
    changed |= {
        f"remove:{path}"
        for path in set(base.removals) ^ set(head.removals)
    }
    return sorted(changed)


def classify(axis, base, head):
    """Classify one repository from its BASE and HEAD render sets."""
    if not head.checked:
        return RepoVerdict(
            VERDICT_CANNOT_CHECK,
            None,
            False,
            head.error or "the head side could not be checked",
        )
    if not head.ok:
        detail = head.error or "the head side did not render"
        if not base.checked and base.error:
            detail += f"; the base side could not be checked: {base.error}"
        extra = None
        if base.checked and axis == AXIS_PIN:
            extra = EXTRA_REGRESSION if base.ok else EXTRA_BOTH_FAIL
        return RepoVerdict(VERDICT_BREAKS, extra, False, detail)
    if not base.checked:
        return RepoVerdict(
            VERDICT_CANNOT_CHECK,
            None,
            False,
            base.error or "the base side could not be checked",
        )
    if (
        base.ok
        and base.files == head.files
        and base.removals == head.removals
    ):
        verdict = VERDICT_SAME
    else:
        verdict = VERDICT_CHANGES
    extra = None
    if axis == AXIS_PIN and not base.ok:
        extra = EXTRA_REPAIRED
    needs_newer_ref = axis == AXIS_PIN and not base.parsed and head.parsed
    if verdict == VERDICT_SAME:
        detail = ""
    else:
        changed = _changed_files(base, head)
        detail = (
            "changed: " + ", ".join(changed)
            if changed
            else "the delivered bytes differ"
        )
    if needs_newer_ref:
        caveat = (
            "needs-newer-ref: the head manifests parse at the new pin, "
            "not at ours"
        )
        detail = caveat if not detail else f"{detail}; {caveat}"
    return RepoVerdict(verdict, extra, needs_newer_ref, detail)

def build_report(base, head, axis, base_ref, head_ref, rows, notes=()):
    """The report object both output formats read."""
    entries = []
    for touch, verdict in rows:
        entries.append(
            {
                "name": touch.name,
                "change": touch.change,
                "verdict": verdict.verdict,
                "extra": verdict.extra,
                "needs_newer_ref": verdict.needs_newer_ref,
                "detail": verdict.detail,
            }
        )
    summary = {
        key: sum(1 for entry in entries if entry["verdict"] == key)
        for key in (
            VERDICT_SAME,
            VERDICT_CHANGES,
            VERDICT_BREAKS,
            VERDICT_CANNOT_CHECK,
        )
    }
    for key in (EXTRA_REGRESSION, EXTRA_REPAIRED, EXTRA_BOTH_FAIL):
        summary[key] = sum(1 for entry in entries if entry["extra"] == key)
    summary["needs_newer_ref"] = sum(
        1 for entry in entries if entry["needs_newer_ref"]
    )
    return {
        "base": base,
        "head": head,
        "axis": axis,
        "base_ref": base_ref,
        "head_ref": head_ref,
        "repositories": entries,
        "summary": summary,
        "notes": list(notes),
    }


def to_json(report):
    return json.dumps(report, indent=2)


def to_markdown(report):
    if report["axis"] == AXIS_PIN:
        heading = (
            f"# Fleet review: pin bump "
            f"({report['base_ref']} -> {report['head_ref']})"
        )
        axis_line = "Axis: pin — the CLIs vary; the manifests are held constant."
    else:
        heading = (
            f"# Fleet review: config change (pin {report['base_ref']})"
        )
        axis_line = (
            "Axis: config — the manifests vary; the pin is held at "
            f"{report['base_ref']}."
        )
    lines = [heading, "", axis_line, ""]
    entries = report["repositories"]
    if not entries:
        lines.append("No repositories are touched by this change.")
    else:
        lines.append("| repository | change | verdict | note |")
        lines.append("|---|---|---|---|")
        for entry in entries:
            verdict = entry["verdict"]
            if entry["extra"]:
                verdict += f"/{entry['extra']}"
            name = " ".join(entry["name"].split()).replace("|", "\\|")
            note = " ".join(entry["detail"].split()).replace("|", "\\|")
            lines.append(
                f"| {name} | {entry['change']} | {verdict} | {note} |"
            )
        lines.append("")
        summary = report["summary"]
        lines.append(
            "Summary: "
            f"{summary[VERDICT_SAME]} same, "
            f"{summary[VERDICT_CHANGES]} changes, "
            f"{summary[VERDICT_BREAKS]} breaks, "
            f"{summary[VERDICT_CANNOT_CHECK]} could not check"
        )
    if report.get("notes"):
        lines += ["", "## Notes", ""]
        lines += [f"- {note}" for note in report["notes"]]
    return "\n".join(lines).rstrip() + "\n"


def exit_status(report):
    """0 when every repository is unchanged, 2 when any could not be checked,
    1 when any needs attention."""
    if any(
        entry["verdict"] == VERDICT_CANNOT_CHECK
        for entry in report["repositories"]
    ):
        return 2
    if any(
        entry["verdict"] != VERDICT_SAME or entry["needs_newer_ref"]
        for entry in report["repositories"]
    ):
        return 1
    return 0


class ArtifactReport(NamedTuple):
    """One changed manifest as the `status-gate` artifact recorded it.

    The gate writes `table.txt` (its verdict text), `payload.json` (the raw
    `repos status --json`) and `revisions.json`; `manifest` is the path from
    the last. `issue` says why this record cannot be read, so a missing
    payload is a sentence in the comment, never a traceback.
    """

    manifest: str
    payload: str | None
    table: str = ""
    issue: str = ""
    base: str = ""
    head: str = ""


class Health(NamedTuple):
    """What `fleet health` printed, and the status it exited with.

    `exit` is 0 clean, 1 findings, 2 could not check, or None when the
    command did not run. A repository in `unchecked` was not read, which is
    not the same as clean.
    """

    exit: int | None
    findings: dict
    unchecked: tuple = ()
    problems: tuple = ()

    @property
    def checked(self):
        return self.exit is not None


HEALTH_LINE = re.compile(r"^health: repo=(\S+) (.*)$")
HEALTH_ITEM = re.compile(r"file=(\S+) reason=(\S+)(?: (.*))?$")
HEALTH_PROBLEMS = re.compile(r"^problems=\d+ (.*)$")


def parse_health(text, exit_code):
    """The `health:` and `problem:` lines `fleet health` prints, as a Health."""
    findings = {}
    unchecked = []
    problems = []
    for line in text.splitlines():
        if line.startswith("problem: "):
            problems.append(line[len("problem: "):])
            continue
        match = HEALTH_LINE.match(line)
        if not match:
            continue
        repo, rest = match.groups()
        if rest == "could-not-check":
            unchecked.append(repo)
            continue
        match = HEALTH_PROBLEMS.match(rest)
        if match is None:
            if rest == "clean":
                findings.setdefault(repo, [])
            continue
        items = []
        for item in match.group(1).split("; "):
            found = HEALTH_ITEM.match(item)
            if found:
                items.append(
                    {
                        "file": found.group(1),
                        "reason": found.group(2),
                        "detail": found.group(3) or "",
                    }
                )
        findings[repo] = items
    return Health(exit_code, findings, tuple(unchecked), tuple(problems))


def _read(path):
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read()
    except OSError:
        return None


def read_artifact(root):
    """The `status-gate` artifact: one directory per changed manifest.

    A directory the gate never wrote, or a manifest directory with no
    `payload.json`, yields a record that says so instead of stopping the
    comment. The comment reads this and never asks the fleet a second time.
    """
    if not os.path.isdir(root):
        return []
    reports = []
    for name in sorted(os.listdir(root)):
        directory = os.path.join(root, name)
        if not os.path.isdir(directory):
            continue
        manifest = name
        base = head = ""
        revisions = _read(os.path.join(directory, "revisions.json"))
        if revisions is not None:
            try:
                recorded = json.loads(revisions)
                manifest = recorded.get("manifest") or name
                base = recorded.get("base") or ""
                head = recorded.get("head") or ""
            except (AttributeError, ValueError, TypeError):
                pass
        payload = _read(os.path.join(directory, "payload.json"))
        table = _read(os.path.join(directory, "table.txt")) or ""
        issue = "" if payload is not None else (
            f"the gate published no payload for {manifest}"
        )
        reports.append(
            ArtifactReport(manifest, payload, table, issue, base, head)
        )
    return reports


def _gate_lines(table):
    """The gate's own notes, problems and verdict, without its fixed-width table."""
    return [
        line
        for line in table.splitlines()
        if line.startswith(("note:", "problem:", "verdict:"))
    ]


def _expected_ref(docs):
    """The one `expected_ref` the payload reports, or None.

    Not `current_ref`: the live fleet records the commit it installed, so a
    repository that already runs this tag still reports a SHA there. The
    manifest's own `expected_ref` is the ref this change moves the fleet to.
    """
    refs = set()
    for doc in docs:
        for row in doc.get("repos") or []:
            expected = row.get("expected_ref") if isinstance(row, dict) else None
            if isinstance(expected, str) and expected:
                refs.add(expected)
    return refs.pop() if len(refs) == 1 else None


def _health_cell(name, health):
    if name in health.unchecked:
        return "could not check"
    found = health.findings.get(name)
    if not found:
        return "-"
    return f"{len(found)} finding" + ("" if len(found) == 1 else "s")


def _report_rows(reports):
    """The payload's repositories, the parsed payloads, and what was unreadable."""
    rows = {}
    docs = []
    issues = []
    doc_extras = []
    for report in reports:
        if report.payload is None:
            if report.issue:
                issues.append(report.issue)
            continue
        try:
            parsed, doc_extra = check_status.parse_payload(report.payload)
        except check_status.CannotCheck as exc:
            issues.append(
                f"the payload for {report.manifest} could not be read: {exc}"
            )
            continue
        docs.append(json.loads(report.payload))
        doc_extras.append((report.manifest, doc_extra))
        for row in parsed:
            if row["config_compatibility"] == "unknown":
                verdict = "cannot check"
            elif row["config_compatibility"] == "incompatible":
                verdict = "cannot read config"
            elif row["error"]:
                verdict = "error"
            elif row["fields"]:
                verdict = VERDICT_CHANGES
            elif not row["installed"]:
                verdict = "not installed"
            else:
                verdict = VERDICT_SAME
            rows[row["name"]] = {
                "name": row["name"],
                "verdict": verdict,
                "drift": ", ".join(row["fields"]) or "-",
                "unread": row["extra"],
            }
    return rows, docs, issues, doc_extras


_FIELD_LIMIT = 200
_SECTION_LIMIT = 4000


def _clip(text, limit=_FIELD_LIMIT):
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _unread_lines(rows, doc_extras):
    """A muted section for fields the gate carried and this review does not judge."""
    reported = sorted(
        (name, row["unread"]) for name, row in rows.items() if row.get("unread")
    )
    reported += sorted(
        (f"payload ({manifest})", extra)
        for manifest, extra in doc_extras
        if extra
    )
    if not reported:
        return []
    lines = [
        "",
        "<details>",
        "<summary>Fields `repos status` reported that this review does not "
        "judge</summary>",
        "",
    ]
    used = 0
    for label, unread in reported:
        fields = ", ".join(
            f"{drift_report.code_span(_clip(str(key)))} = "
            f"{drift_report.code_span(_clip(json.dumps(value, sort_keys=True)))}"
            for key, value in sorted(unread.items())
        )
        line = f"- {drift_report.code_span(label)}: {fields}"
        if used + len(line) > _SECTION_LIMIT:
            lines.append("- ... (the rest is too large to show)")
            break
        lines.append(line)
        used += len(line)
    lines += ["", "</details>"]
    return lines


def _health_summary(health):
    finding_count = sum(len(items) for items in health.findings.values())
    repos = sum(1 for items in health.findings.values() if items)
    if not health.checked:
        return "`fleet health` was not run for this change."
    if health.exit == 2:
        if health.unchecked:
            sentence = (
                "`fleet health` exited 2: could not check "
                f"{len(health.unchecked)} "
                f"repositor{'y' if len(health.unchecked) == 1 else 'ies'}. "
                "A repository it could not read is not clean."
            )
        else:
            sentence = (
                "`fleet health` exited 2: could not check this change. A "
                "repository it could not read is not clean."
            )
        if finding_count:
            sentence += (
                f" It also found {finding_count} problem"
                f"{'' if finding_count == 1 else 's'} in {repos}."
            )
        return sentence
    if health.exit == 1 and not finding_count:
        return (
            "`fleet health` exited 1 without printing a finding; that is not "
            "a clean result, so the unmanaged files could not be checked."
        )
    if not finding_count:
        return f"`fleet health` exited {health.exit}: no findings."
    return (
        f"`fleet health` exited {health.exit}: {finding_count} "
        f"finding{'' if finding_count == 1 else 's'} in {repos} "
        f"repositor{'y' if repos == 1 else 'ies'}."
    )


def _config_lead(rows, docs):
    """What a config edit re-renders, or why the gate cannot say."""
    sentences = ["The edit re-renders the repositories whose declaration moved."]
    errored = sorted(
        name for name, row in rows.items() if row["verdict"] == "error"
    )
    missing = sorted(
        name for name, row in rows.items() if row["verdict"] == "not installed"
    )
    drifted = sorted(
        name for name, row in rows.items() if row["verdict"] == VERDICT_CHANGES
    )
    unreadable = sorted(
        name
        for name, row in rows.items()
        if row["verdict"] == "cannot read config"
    )
    unchecked = sorted(
        name for name, row in rows.items() if row["verdict"] == "cannot check"
    )
    if unreadable:
        sentences.append(
            "`repos status` cannot read the installed config of "
            + ", ".join(f"`{name}`" for name in unreadable)
            + "; the release cannot render it until it is re-installed."
        )
    if unchecked:
        sentences.append(
            "`repos status` cannot determine config compatibility for "
            + ", ".join(f"`{name}`" for name in unchecked)
            + "; whether the fleet matches this revision is unknown."
        )
    if errored:
        sentences.append(
            "`repos status` could not read "
            + ", ".join(f"`{name}`" for name in errored)
            + "; "
            + ("the repository's state is unknown" if len(errored) == 1
               else "their state is unknown")
            + "."
        )
    if missing:
        sentences.append(
            " ".join(f"`{name}`" for name in missing)
            + (" is not installed." if len(missing) == 1 else " are not installed.")
        )
    if drifted:
        sentences.append(
            "`repos status` reports drift on "
            + ", ".join(f"`{name}`" for name in drifted)
            + "; the apply after the merge converges it, or the gate names "
            "what it will not."
        )
    if len(sentences) == 1:
        if docs and all(row["verdict"] == VERDICT_SAME for row in rows.values()):
            sentences.append(
                "`repos status` reports no drift, so the fleet already "
                "matches this revision."
            )
        else:
            sentences.append(
                "The gate published no readable payload, so whether the fleet "
                "matches this revision is not shown here."
            )
    return " ".join(sentences)


def compose_comment(artifact, health, axis, head_sha):
    """The sticky pull-request comment, from the gate's artifact and health.

    The marker is the one the job already posts, so the next run updates that
    comment in place. The axis decides the lead: a pin bump leads with what
    the release changes per repository, a config edit with what the edit
    re-renders. A missing artifact says so; it never becomes a second query.
    """
    rows, docs, issues, doc_extras = _report_rows(artifact)
    for name in list(health.findings) + list(health.unchecked):
        rows.setdefault(
            name, {"name": name, "verdict": "-", "drift": "-"}
        )
    ref = _expected_ref(docs)

    lines = [
        f"<!-- fleet-review head={head_sha} -->",
        f"Reviewed head {head_sha}.",
        "",
    ]
    if axis == AXIS_PIN:
        heading = "# Fleet review: pin bump" + (f" ({ref})" if ref else "")
        axis_line = "Axis: pin — the CLIs vary; the manifests are held constant."
        lead = "## What the release changes"
        movement = (
            f"`github.fullsend_ref` moves to {ref}. "
            "Per repository, `repos status` reports:"
            if ref
            else "Per repository, `repos status` reports:"
        )
    elif axis == AXIS_CONFIG:
        heading = "# Fleet review: config change" + (
            f" (pin {ref})" if ref else ""
        )
        axis_line = "Axis: config — the manifests vary; the pin is held constant."
        lead = "## What this edit changes"
        movement = _config_lead(rows, docs)
    else:
        heading = "# Fleet review"
        axis_line = (
            "Axis: could not be read from the two revisions; the gate's table "
            "is below."
        )
        lead = "## What the gate reports"
        movement = ""
    lines += [heading, "", axis_line, "", lead]
    if movement:
        lines.append(movement)
    lines.append("")
    lines.append("| repository | status | drift | health |")
    lines.append("|---|---|---|---|")
    order = {
        "error": 0,
        "cannot read config": 1,
        "cannot check": 2,
        VERDICT_CHANGES: 3,
        "not installed": 4,
        VERDICT_SAME: 5,
    }
    for name in sorted(
        rows, key=lambda name: (order.get(rows[name]["verdict"], 3), name)
    ):
        row = rows[name]
        lines.append(
            f"| {row['name']} | {row['verdict']} | {row['drift']} "
            f"| {_health_cell(name, health)} |"
        )

    lines += ["", "## Status gate"]
    if not artifact:
        lines += [
            "**Could not read the status gate artifact.** The gate published "
            "no payload for this change, so this comment has no table of its "
            "own. The gate's check is the authority; this review does not ask "
            "the fleet a second time."
        ]
    else:
        for report in artifact:
            gate = _gate_lines(report.table)
            lines.append(f"- `{report.manifest}`")
            if gate:
                lines += [f"  - {line}" for line in gate]
            else:
                lines.append("  - the gate published no verdict for this manifest.")
    if issues:
        lines.append("")
        lines += [f"> Could not read: {issue}" for issue in issues]

    lines += ["", "## Health (unmanaged files)", _health_summary(health)]
    lines += [f"- {problem}" for problem in health.problems]
    for name in sorted(set(health.findings) | set(health.unchecked)):
        if name in health.unchecked:
            lines.append(f"- {name}: could not check")
            continue
        for finding in health.findings[name]:
            detail = f" ({finding['detail']})" if finding["detail"] else ""
            lines.append(
                f"- {name}: `{finding['file']}` {finding['reason']}{detail}"
            )
    clean = sorted(
        name
        for name, items in health.findings.items()
        if not items and name not in health.unchecked
    )
    if clean:
        lines.append(
            "Clean: " + ", ".join(f"`{name}`" for name in clean) + "."
        )
    lines += _unread_lines(rows, doc_extras)
    return "\n".join(lines).rstrip() + "\n"
