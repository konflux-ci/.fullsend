#!/usr/bin/env python3
"""Normalise a commit message to the fleet convention.

Reads a message on stdin, writes the normalised message on stdout:

  * title <= 72 columns, using the canonical form
    "chore(KFLUXDP-NNNN): converge to the v0.57.1 managed install" when the
    original title carries a ticket key and talks about converging;
  * body wrapped at 70 columns, paragraphs preserved;
  * trailers (Assisted-by, Signed-off-by, ...) kept, and a Signed-off-by
    added when missing.

Why the widths: several konflux-ci repos run gitlint with the default
72-column title/body limits (segment-bridge, integration-service among them)
and the limit is a required check on some. `fullsend repos install` writes
its own commit message, so it needs the same normalisation.
"""
import re
import sys
import textwrap

TITLE_MAX = 72
BODY_MAX = 70
SIGNOFF = "Signed-off-by: Danny Baez <dbaez@redhat.com>"


def normalise(msg: str, key: str | None = None) -> str:
    lines = msg.strip("\n").splitlines()
    title = lines[0].strip() if lines else ""
    body_lines = lines[1:]

    match = re.search(r"KFLUXDP-\d+", title)
    ticket = match.group(0) if match else key
    # An explicit key means the caller knows this commit converges the repo
    # (installer-generated messages carry no ticket of their own).
    if ticket and (key or "converge" in title.lower() or "re-render" in title.lower()):
        title = f"chore({ticket}): converge to the v0.57.1 managed install"
    elif len(title) > TITLE_MAX:
        title = title[: TITLE_MAX - 3].rstrip() + "..."

    body, trailers = [], []
    for line in body_lines:
        stripped = line.strip()
        if re.match(r"^(Assisted-by|Signed-off-by|Co-authored-by|Reviewed-by):", stripped):
            trailers.append(stripped)
        else:
            body.append(line)

    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", "\n".join(body)) if p.strip()]
    out = [title, ""]
    for paragraph in paragraphs:
        out.append(textwrap.fill(" ".join(paragraph.split()), width=BODY_MAX))
        out.append("")
    if not any(t.startswith("Signed-off-by:") for t in trailers):
        trailers.append(SIGNOFF)
    out.extend(trailers)
    return "\n".join(out).rstrip() + "\n"


if __name__ == "__main__":
    key = sys.argv[1] if len(sys.argv) > 1 else None
    sys.stdout.write(normalise(sys.stdin.read(), key))
