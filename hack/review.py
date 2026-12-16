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
the repository's default branch to its resulting text. Nothing here reads a
forge, a network connection or a clone, so the classifier is tested from the
rules, not from itself.
"""

from __future__ import annotations

import json
from typing import NamedTuple

import check_shim_policy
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
