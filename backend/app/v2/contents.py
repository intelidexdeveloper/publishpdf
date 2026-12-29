"""A PDF's own contents page (a manual's, a handbook's, a report's) as a contents list.

    tidy_contents(doc, pages) -> number of entries rebuilt

The lines of a contents page are a title, a run of leader dots and a page number
("Registration.............8", "7.Effects....23"). Read as prose they came out glued into
paragraphs ("Stereo 21 Drive 21 Var 21"), and each "Title.....8" read as one identifier figure
(a "number" to check that is no figure at all). Here every such line on a page labelled
"contents", or on a page most of whose lines are leader lines (an index, a list of figures), is
one item of a nested list: its title as printed, then its page number, without the dots (the
numbers stay figures, read off the line: pdf.leader_parts parts "Title.....8" into words); the
nesting is the line's indent (or its own chapter number, "13.Wavetable Editor"). The figures read
off those lines are dropped. Lines that aren't entries (the page's title, a note) stay as they
were. Every piece id stays on the page, so nothing is lost or shown twice.
"""

from __future__ import annotations

import re
from typing import Any

# "Title ....... 12", "Title…… 12", "Title . . . . 12", "Title______12": a leader of 3+ dots
LEADER = re.compile(r"^(?P<title>.*?\S)?[\s]*(?:(?:\.\s?){3,}|…+|_{3,}|·{3,})[\s.·…_]*(?P<page>[0-9]{1,4}|[ivxlcdm]{1,6})\s*$",
                    re.I)
CHAPTER = re.compile(r"^\d{1,3}\s?\.\s?\D")          # "13.Wavetable Editor", "2. Introduction"
LEADER_SHARE = 0.6        # a page not labelled "contents" whose lines are mostly leaders: an index
MIN_ENTRIES = 3
TEXT_TYPES = ("list", "paragraph", "heading", "other")


def parse(line: str) -> tuple[str, str] | None:
    """(title, page) of a contents line, else None. A line that is only the leader and its number
    (the title wrapped onto the line above) has an empty title."""
    m = LEADER.match(line.strip())
    if not m:
        return None
    return (m.group("title") or "").strip(), m.group("page")


def _block_ids(b: dict) -> list[str]:
    if b.get("type") == "list":
        return [i for it in b.get("items") or [] for i in it.get("ids") or []]
    return list(b.get("ids") or [])


def _fig_refs(x: Any, out: set[str]) -> set[str]:
    if isinstance(x, dict):
        if isinstance(x.get("f"), str):
            out.add(x["f"])
        for v in x.values():
            _fig_refs(v, out)
    elif isinstance(x, list):
        for v in x:
            _fig_refs(v, out)
    return out


def _levels(xs: list[float]) -> dict[float, int]:
    """Indents to nesting levels: x positions within 4 pt are one level, left to right."""
    lv: dict[float, int] = {}
    stops: list[float] = []
    for x in sorted(set(round(v, 1) for v in xs)):
        if not stops or x - stops[-1] > 4:
            stops.append(x)
        lv[x] = len(stops)
    return lv


def _entry_pages(doc: dict, texts: dict[str, dict]) -> set[int]:
    roles = {p.get("page"): p.get("page_role") for p in doc.get("pages") or []}
    by_page: dict[int, list[str]] = {}
    for pid, t in texts.items():
        by_page.setdefault(t["page"], []).append(t["text"])
    out = set()
    for n, lines in by_page.items():
        hits = sum(1 for ln in lines if parse(ln))
        if hits >= MIN_ENTRIES and (roles.get(n) == "contents" or hits / max(1, len(lines)) >= LEADER_SHARE):
            out.add(n)
    return out


def _line_runs(text: str, figs: list[dict]) -> list[dict] | None:
    """The runs of one contents line, its leader left out: text, and the figures set on the line
    (in their order on it) where the line prints them. None when a figure's digits can't be placed
    or a digit would be left in text (every number on a page is a figure)."""
    got = parse(text)
    if got is None:
        return None
    title, num = got
    return _place(f"{title} {num}".strip() if title else num, figs)


def _place(clean: str, figs: list[dict]) -> list[dict] | None:
    """`clean` as runs: text, and each figure where its digits are (in order). None when one
    can't be placed or a digit would be left in text."""
    runs: list[dict] = []
    at = 0
    for f in figs:
        raw = str(f.get("raw") or "")
        k = clean.find(raw, at) if raw else -1
        if k < 0:
            return None
        if k > at:
            runs.append({"t": clean[at:k]})
        runs.append({"f": f["id"]})
        at = k + len(raw)
    if at < len(clean):
        runs.append({"t": clean[at:]})
    if any(re.search(r"\d", r["t"]) for r in runs if "t" in r):
        return None
    return runs


def _nearest_line(f: dict, lines: list[tuple[str, dict]]) -> str | None:
    """The id of the line (of `lines`, on the figure's page) a figure is set on: the one whose box
    holds its centre, the nearest by its middle when two do (a number boxed across two lines)."""
    src = f.get("source") or {}
    b = src.get("bbox") or [0, 0, 0, 0]
    x, y = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
    best, gap = None, None
    for i, ln in lines:
        box = ln["bbox"]
        if ln["page"] != src.get("page") or not (box[0] - 1 <= x <= box[2] + 1 and box[1] - 1 <= y <= box[3] + 1):
            continue
        d = abs(y - (box[1] + box[3]) / 2)
        if gap is None or d < gap:
            best, gap = i, d
    return best


def tidy_contents(doc: dict, pages: list[dict]) -> int:
    """Rebuild the contents pages of the v2 document `doc` in place (see the module); `pages` are
    the pieces pages (their text lines: id, text, bbox). Returns how many entries were rebuilt."""
    texts: dict[str, dict] = {}
    for pg in pages or []:
        for t in pg.get("text") or []:
            if t.get("id") and isinstance(t.get("text"), str):
                texts[t["id"]] = {"id": t["id"], "page": pg["page"], "text": t["text"],
                                  "bbox": t.get("bbox") or [0, 0, 0, 0]}
    wanted = _entry_pages(doc, texts)
    if not wanted:
        return 0
    figures = doc.get("figures") or {}
    # (the nesting is read from the indents of every entry on the page, not of one block)
    levels_of = {n: _levels([t["bbox"][0] for t in texts.values() if t["page"] == n and parse(t["text"])])
                 for n in wanted}
    rebuilt = 0
    for s in doc.get("sections") or []:
        heading_ids = set(s.get("heading_ids") or [])
        page = None
        out: list[dict] = []
        run: dict | None = None             # the list being built on this page
        for b in s.get("blocks") or []:
            if b.get("type") == "page_marker":
                page, run = b.get("page"), None
                out.append(b)
                continue
            ids = _block_ids(b)
            lines = [texts[i] for i in ids if i in texts]
            hits = sum(1 for ln in lines if parse(ln["text"]))
            items = None
            if lines and all(ln["page"] in wanted for ln in lines) and b.get("type") in TEXT_TYPES and hits and not heading_ids & set(ids) \
                    and hits >= len(lines) - hits:
                items = _items(b, ids, texts, figures, levels_of)
            if items is None:
                # (a block that is mostly not entries, or whose numbers can't be placed, stays as it was)
                out.append(b)
                run = None
                continue
            on = lines[0]["page"]
            if run is None or run["page"] != on:
                # (one list per page: a page's entries stay with that page)
                run = {"id": b.get("id"), "type": "list", "ordered": False, "start": None, "items": [],
                       "ids": [], "contents": True, "source": b.get("source"), "page": on}
                out.append(run)
            run["items"].extend(items)
            run["ids"].extend(i for it in items for i in it["ids"])
            rebuilt += sum(1 for it in items if it.get("entry"))
            for it in items:
                it.pop("entry", None)
        for x in out:
            if x.get("contents"):
                x.pop("page", None)
        s["blocks"] = out
    # figures no block shows any more (a leader read as part of one) are no figures of the page
    still = _fig_refs(doc.get("sections"), set())
    for k in [k for k, f in figures.items() if (f.get("source") or {}).get("page") in wanted and k not in still]:
        figures.pop(k, None)
    return rebuilt


def _items(b: dict, ids: list[str], texts: dict, figures: dict, levels_of: dict) -> list[dict] | None:
    """The contents entries of one block, each with its lines' ids and the figures set on them;
    None when the block can't be read as entries (it then stays as it was)."""
    def level(ln: dict, text: str) -> int:
        if CHAPTER.match(text):
            return 1
        return min(3, (levels_of.get(ln["page"]) or {}).get(round(ln["bbox"][0], 1), 1))

    refs = [figures[k] for k in sorted(_fig_refs(b, set())) if k in figures]
    block_lines = [(i, texts[i]) for i in ids if i in texts]
    line_of: dict[str, list[dict]] = {}
    for f in refs:
        if (i := _nearest_line(f, block_lines)) is not None:
            line_of.setdefault(i, []).append(f)
    if sum(len(v) for v in line_of.values()) < len(refs):
        return None                                  # a figure of the block set on none of its lines
    items: list[dict] = []
    before: list[tuple[str, dict]] = []          # a title wrapped onto lines with no leader
    used: set[str] = set()

    def figs_of(lns: list[dict]) -> list[dict]:
        own = [f for ln in lns for f in sorted(line_of.get(ln["id"], []),
                                                key=lambda f: ((f.get("source") or {}).get("bbox") or [0])[0])]
        return [f for f in own if f["id"] not in used]

    for i in ids:
        ln = texts.get(i)
        if ln is None:
            continue
        got = parse(ln["text"])
        if got is None:
            before.append((i, ln))
            continue
        title = got[0]
        if not re.search(r"\w", title) and items and not before:
            # the leader and number of the title wrapped onto the line above (a lone "." left of
            # the leader is part of it)
            fs = figs_of([ln])
            r = _line_runs(got[1], fs) if fs else None
            if r is None:
                return None
            it = items[-1]
            it["runs"] = [x for x in it["runs"]] + [{"t": " "}] + r
            it["ids"].append(i)
            used.update(f["id"] for f in fs)
            continue
        lns = [t for _, t in before] + [ln]
        joined = " ".join([*(t["text"].strip() for _, t in before), ln["text"].strip()])
        fs = figs_of(lns)
        r = _line_runs(joined, fs)
        if r is None:
            return None
        used.update(f["id"] for f in fs)
        items.append({"level": level(lns[0], joined), "page": lns[0]["page"], "runs": r,
                      "ids": [j for j, _ in before] + [i], "entry": True})
        before = []
    for j, t in before:                          # lines after the last entry: items of their own
        fs = figs_of([t])
        text = t["text"].strip()
        r = _place(text, fs)
        if r is None:
            return None
        used.update(f["id"] for f in fs)
        items.append({"level": level(t, text), "page": t["page"], "runs": r, "ids": [j]})
    return items
