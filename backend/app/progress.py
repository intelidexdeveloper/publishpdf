"""A build's progress as a short list of plain steps, for the progress screen.

    steps_for(stage, edition=..., reads_pdf=..., idle_seconds=..., waiting=...) -> {"steps": [...], ...}

The pipeline writes a technical stage text as it goes ("extract: reading page 3 of 37",
"render: saving file 40 of 210", "validate: Completeness (2 of 2)"). A person sees instead the
build's steps in order, each done, running or still to come, the running one with how far it is
("Page 3 of 37"), and, when it has stopped moving for STUCK_AFTER_SECONDS, that it has: which step
is slow is then plain, not hidden behind one progress bar.

The steps depend on the build: the exact PDF look draws each page as printed (no designing step);
a rebuild (a new design, a confirmed figure) doesn't read the PDF again.
"""

from __future__ import annotations

import re
from typing import Any

# A running step that hasn't moved for this long is said to be slow. Reading one page or
# naming the chapters is one AI request: a minute or two at worst, so four minutes is not normal.
STUCK_AFTER_SECONDS = 240

# (key, title) in the order they run. "design" is the web look's only.
READ = ("read", "Reading your PDF")
DESIGN = ("design", "Designing the web page")
BUILD_WEB = ("build", "Building the web page")
BUILD_EXACT = ("build", "Drawing every page")
SAVE = ("save", "Saving the web page")
CHECK = ("check", "Checking every figure")
READY = ("ready", "Ready for your review")

# The checks' names as the pipeline gives them (validation.AGENTS), in plain words.
CHECK_WORDS = {
    "Source trace": "Finding each figure in the PDF",
    "Second PDF parser": "Reading each figure a second way",
    "Visual re-read": "Reading the page pictures again",
    "Arithmetic": "Checking that totals add up",
    "Cross-table consistency": "Comparing figures across tables",
    "Periods & units": "Checking periods and units",
    "Web page check": "Matching the web page to the PDF",
    "Completeness": "Making sure nothing on the pages is missing",
    "Human review": "Picking out figures for you to look at",
    "Schema": "Final checks",
}

_COUNT = re.compile(r"(\d+) of (\d+)")


def _count(text: str) -> tuple[int, int] | None:
    m = _COUNT.search(text)
    return (int(m.group(1)), int(m.group(2))) if m else None


def _where(stage: str, edition: str) -> tuple[str, str | None, tuple[int, int] | None]:
    """(step key, what it is doing in plain words, (done, total) when it counts) of a stage text."""
    s = (stage or "").strip()
    head, _, rest = s.partition(":")
    rest = rest.strip()
    n = _count(rest)
    if head == "extract":
        if rest.startswith("reading scanned page") and n:
            return "read", f"Reading the text on scanned page {n[0]} of {n[1]}", n
        if rest.startswith("reading page") and n:
            return "read", f"Page {n[0]} of {n[1]}", n
        if rest.startswith("saving pictures"):
            return "read", "Saving the pictures", None
        if rest.startswith("naming the document"):
            return "read", "Giving it a title", None
        return "read", "Opening the file", None
    if head == "render":
        if rest.startswith("saving file") and n:
            return "save", f"{min(100, round(100 * n[0] / max(1, n[1])))}% saved", n
        if rest.startswith("naming the chapters"):
            # (the web look names its chapters before it designs; the exact look after drawing)
            return ("build" if edition == "exact" else "design"), "Naming the chapters", None
        if rest.startswith("laying out page") and n:
            return "design", f"Page {n[0]} of {n[1]}", n
        if rest.startswith("building page") and n:
            return "build", f"Page {n[0]} of {n[1]}", n
        if rest.startswith("drawing the pages"):
            return "build", "Starting on the pages", None
        if rest.startswith("drawing the sections"):
            return "build", "Putting the sections together", None
        return ("build" if edition == "exact" else "design"), "Getting started", None
    if head == "validate":
        m = re.match(r"(.+?) \((\d+) of (\d+)\)", rest)
        if m:
            return "check", CHECK_WORDS.get(m.group(1), m.group(1)), (int(m.group(2)), int(m.group(3)))
        return "check", "Getting started", None
    return "", None, None


def steps_for(stage: str | None, *, edition: str = "web", reads_pdf: bool = True,
              idle_seconds: int | None = None, waiting: bool = False) -> dict[str, Any]:
    """The build's steps, each {key, title, state: done | running | todo, detail, done, total},
    and whether the running step looks stuck (it hasn't moved for STUCK_AFTER_SECONDS)."""
    order = ([READ] if reads_pdf else []) + ([] if edition == "exact" else [DESIGN]) + \
        [BUILD_EXACT if edition == "exact" else BUILD_WEB, SAVE, CHECK, READY]
    keys = [k for k, _ in order]
    at, detail, count = _where(stage or "", edition)
    if at not in keys:
        at, detail, count = keys[0], None, None
    current = keys.index(at)
    steps = []
    for i, (key, title) in enumerate(order):
        state = "done" if i < current else "running" if i == current else "todo"
        if key == "ready":
            state = "todo"
        row: dict[str, Any] = {"key": key, "title": title, "state": state}
        if state == "running":
            row["detail"] = "Waiting for a free spot to start" if waiting else detail
            if count and not waiting:
                row["done"], row["total"] = count
        steps.append(row)
    stuck = bool(not waiting and idle_seconds is not None and idle_seconds >= STUCK_AFTER_SECONDS)
    return {"steps": steps, "stuck": stuck,
            "idle_minutes": (idle_seconds // 60) if stuck and idle_seconds is not None else None}
