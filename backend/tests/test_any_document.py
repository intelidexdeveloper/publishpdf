"""PDFs that aren't financial reports: a scan read with OCR (app.v2.ocr_layer), a manual's
contents page with leader dots (pdf.leader_parts, app.v2.contents), the exact edition's headings
as heading elements (pages.pieces_html), and a general document asked no year or period. The
PDFs are built in the test."""
from __future__ import annotations

import shutil

import pymupdf
import pytest

from app.extraction.detect import detect_metadata
from app.extraction.pdf import leader_parts, text_layer_words
from app.reports import validate_metadata
from app.v2 import contents, ocr_layer


def _scan() -> bytes:
    """A one-page PDF whose page is only a picture of a letter (a phone scan)."""
    text = pymupdf.open()
    p = text.new_page(width=595, height=842)
    p.insert_text((72, 120), "Possession Letter", fontname="hebo", fontsize=26)
    p.insert_textbox(pymupdf.Rect(72, 160, 520, 400), "We are pleased to hand over possession of your flat "
                     "in Tower 5 on the twentieth floor.", fontname="helv", fontsize=14)
    png = p.get_pixmap(dpi=200).tobytes("png")
    scan = pymupdf.open()
    scan.new_page(width=595, height=842).insert_image(pymupdf.Rect(0, 0, 595, 842), stream=png)
    return scan.tobytes()


@pytest.mark.skipif(not shutil.which("tesseract"), reason="needs Tesseract")
def test_a_scanned_page_gets_a_text_layer_read_with_ocr():
    data = _scan()
    assert not pymupdf.open(stream=data)[0].get_text().strip()
    out, pages = ocr_layer.add_text_layer(data)
    assert pages == [1]
    words = " ".join(w.text for w in text_layer_words(pymupdf.open(stream=out)[0])[0])
    assert "Possession" in words and "Tower" in words
    # the picture is kept as it was: the words are an invisible layer over it
    assert pymupdf.open(stream=out)[0].get_images()


def test_a_pdf_with_text_is_left_as_it_is():
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "A page with its own words on it.", fontsize=12)
    data = doc.tobytes()
    assert ocr_layer.add_text_layer(data) == (data, [])


def _chars(s: str) -> list:
    return [(c, (i, 0, i + 1, 1)) for i, c in enumerate(s)]


@pytest.mark.parametrize("word,parts", [
    ("Registration.......8", ["Registration", ".......", "8"]),
    ("7.Effects....23", ["7.Effects", "....", "23"]),
    (".........21", [".........", "21"]),
    ("Mix……22", ["Mix", "……", "22"]),
    ("wait...then", ["wait...then"]),          # an ellipsis in prose is no leader
    ("3.5", ["3.5"]),
])
def test_a_contents_leader_parts_its_word(word, parts):
    assert ["".join(c for c, _ in p) for p in leader_parts(_chars(word))] == parts


def _manual() -> bytes:
    doc = pymupdf.open()
    p = doc.new_page(width=420, height=595)
    p.insert_text((30, 40), "1. Contents", fontname="hebo", fontsize=20)
    rows = [(30, "2.Introduction", "8"), (45, "Registration", "8"), (45, "Getting in touch", "9"),
            (30, "3.Getting Started", "10"), (45, "Step 1: Add Serum", "10")]
    for k, (x, title, n) in enumerate(rows):
        p.insert_text((x, 80 + 16 * k), title + "." * 30 + n, fontname="helv", fontsize=10)
    return doc.tobytes()


def test_leader_lines_read_as_title_dots_and_number():
    words = [w.text for w in text_layer_words(pymupdf.open(stream=_manual())[0])[0]]
    assert "Registration" in words and "8" in words
    assert not any(w.endswith(".8") or w.startswith("Registration.") for w in words)


def test_a_contents_page_is_a_nested_list_without_its_dots():
    """The labels read the contents page as one paragraph; it becomes a list, one item a line,
    its numbers figures, its dots gone."""
    lines = [("p1-t2", 30, "2.Introduction .............................. 8"),
             ("p1-t3", 45, "Registration .............................. 8"),
             ("p1-t4", 45, "Getting in touch .............................. 9"),
             ("p1-t5", 30, "3.Getting Started .............................. 10")]
    pages = [{"page": 1, "text": [{"id": i, "text": t, "bbox": [x, 80 + 16 * k, 380, 92 + 16 * k]}
                                  for k, (i, x, t) in enumerate(lines)]}]
    figs = {"f1": {"id": "f1", "raw": "2.Introduction", "kind": "identifier", "source": {"page": 1, "bbox": [30, 80, 100, 92]}},
            "f2": {"id": "f2", "raw": "8", "kind": "number", "source": {"page": 1, "bbox": [370, 80, 378, 92]}},
            "f3": {"id": "f3", "raw": "8", "kind": "number", "source": {"page": 1, "bbox": [370, 96, 378, 108]}},
            "f4": {"id": "f4", "raw": "9", "kind": "number", "source": {"page": 1, "bbox": [370, 112, 378, 124]}},
            "f5": {"id": "f5", "raw": "3.Getting", "kind": "identifier", "source": {"page": 1, "bbox": [30, 128, 90, 140]}},
            "f6": {"id": "f6", "raw": "10", "kind": "number", "source": {"page": 1, "bbox": [366, 128, 378, 140]}}}
    runs = [{"f": "f1"}, {"t": " ...... "}, {"f": "f2"}, {"t": " Registration ...... "}, {"f": "f3"},
            {"t": " Getting in touch ...... "}, {"f": "f4"}, {"t": " "}, {"f": "f5"}, {"t": " Started ...... "}, {"f": "f6"}]
    doc = {"pages": [{"page": 1, "page_role": "contents"}], "figures": figs,
           "sections": [{"id": "s1", "heading_ids": ["p1-t1"], "blocks": [
               {"id": "b0", "type": "page_marker", "page": 1, "ids": []},
               {"id": "b1", "type": "paragraph", "runs": runs, "ids": [i for i, _, _ in lines], "source": {"page": 1}}]}]}
    assert contents.tidy_contents(doc, pages) == 4
    block = doc["sections"][0]["blocks"][1]
    assert block["type"] == "list"
    text = [["t" in r and r["t"] or figs[r["f"]]["raw"] for r in it["runs"]] for it in block["items"]]
    assert ["".join(t) for t in text] == ["2.Introduction 8", "Registration 8", "Getting in touch 9", "3.Getting Started 10"]
    assert [it["level"] for it in block["items"]] == [1, 2, 2, 1]
    assert not any("." * 3 in r.get("t", "") for it in block["items"] for r in it["runs"])
    assert set(doc["figures"]) == set(figs)          # every number is still a figure shown


def test_a_page_of_prose_is_not_a_contents_page():
    pages = [{"page": 1, "text": [{"id": "p1-t1", "text": "Serum is a synthesizer...", "bbox": [0, 0, 1, 1]}]}]
    doc = {"pages": [{"page": 1, "page_role": "content"}], "figures": {}, "sections": []}
    assert contents.tidy_contents(doc, pages) == 0


def test_exact_edition_headings_are_heading_elements():
    from app.render import pages as pages_mod
    from app.render.site_exact import heading_boxes
    schema = {"sections": [{"heading_ids": ["p1-t1"], "source": {"page": 1, "bbox": [30, 20, 200, 44]},
                            "blocks": [{"type": "heading", "level": 2, "source": {"page": 1, "bbox": [30, 60, 200, 74]}}]}]}
    boxes = heading_boxes(schema)[1]
    assert [b[4] for b in boxes] == [2, 3]

    class P:
        def __init__(self, text, y):
            self.text, self.baseline, self.size, self.x0, self.x1 = text, y, 12.0, 40.0, 120.0
    ps = [P("Introduction", 40), P("Registration", 72), P("Body text here", 100)]
    html = pages_mod.pieces_html(ps, lambda p: f"<span class=\"w\">{p.text}</span>", boxes)
    assert '<h2 class="wh"><span class="w">Introduction</span></h2>' in html
    assert '<h3 class="wh"><span class="w">Registration</span></h3>' in html
    assert "<h" not in html.split("Registration")[1]


def test_a_manual_is_a_general_document_asked_no_year():
    meta = detect_metadata(_manual(), filename="Serum_Manual.pdf")
    assert meta["report_type"] == "general"
    assert "period" not in meta and "currency" not in meta
    out = validate_metadata({"company_name": "Xfer Records", "report_type": "general", "fiscal_year": None,
                             "period": "", "currency": "", "reporting_unit": ""})
    assert out["period"] == "fy" and out["fiscal_year"] >= 2026 and out["currency"] == "XXX"


def test_a_portfolio_keeps_the_whole_name_on_its_cover():
    import pymupdf

    from app.extraction.detect import detect_metadata
    doc = pymupdf.open()
    p = doc.new_page()
    p.insert_text((72, 90), "Maya Rao", fontsize=28)
    p.insert_text((72, 120), "Product designer · Portfolio", fontsize=14)
    p.insert_text((72, 440), "I design calm, useful software for small teams.", fontsize=12)
    q = doc.new_page()
    q.insert_text((72, 90), "Selected work", fontsize=22)
    q.insert_text((72, 155), "Redesigned sign-up so members book in two taps.", fontsize=11)
    d = detect_metadata(doc.tobytes(), filename="portfolio.pdf")
    assert d["report_type"] == "general" and d["company_name"] == "Maya Rao"


def test_a_stalled_drawing_pool_hands_the_rest_to_this_process(monkeypatch):
    # (a helper that hangs, or is killed for memory, used to freeze a build on "page 1 of 37"
    # until the job's 20-minute limit stopped it)
    import pymupdf

    from app.render import pages as P
    doc = pymupdf.open()
    for n in range(12):
        doc.new_page().insert_text((72, 90), f"Slide {n + 1}: our approach to press coverage", fontsize=16)
    monkeypatch.setenv("PROCESS_WORKERS", "2")
    monkeypatch.setattr(P, "POOL_STALL_SECONDS", 0.001)
    seen = []
    parts, _, _ = P.render_pages({"figures": {}, "headings": {}, "sections": []}, doc.tobytes(), page_methods={},
                                 progress=lambda a, b: seen.append((a, b)), whole=True)
    assert [p["n"] for p in parts] == list(range(1, 13))
    assert seen[-1] == (12, 12)


def test_a_paper_with_a_results_section_and_a_cost_column_is_no_quarterly_report():
    import io

    import pymupdf

    from app.extraction.detect import detect_metadata
    story = pymupdf.Story(html="<h1>Soil Moisture Sensing with Low-Cost Capacitive Probes</h1><h2>Method</h2>"
                               "<table><tr><th>Probe</th><th>Cost (USD)</th></tr><tr><td>A</td><td>4</td></tr></table>"
                               "<h2>3. Results</h2><p>The probes tracked the reference within two percent.</p>")
    buf = io.BytesIO()
    w = pymupdf.DocumentWriter(buf)
    more = True
    while more:
        dev = w.begin_page(pymupdf.paper_rect("a4"))
        more, _ = story.place(pymupdf.Rect(50, 50, 545, 790))
        story.draw(dev)
        w.end_page()
    w.close()
    d = detect_metadata(buf.getvalue())
    assert d["report_type"] == "general"
    assert d.get("company_name") != "Soil"           # the title's first word is no name


def test_an_ocr_page_in_the_exact_look_carries_its_words_unseen():
    import pymupdf

    from app.render import pages as P
    from app.v2.ocr_layer import _tesseract as tesseract, add_text_layer
    if not tesseract():
        pytest.skip("no tesseract here")
    src = pymupdf.open()
    p = src.new_page()
    p.insert_text((72, 120), "NOTICE OF ANNUAL GENERAL MEETING", fontsize=20)
    scan = pymupdf.open()
    sp = scan.new_page(width=p.rect.width, height=p.rect.height)
    sp.insert_image(sp.rect, pixmap=p.get_pixmap(dpi=150))
    ocr, pages = add_text_layer(scan.tobytes())
    assert pages == [1]
    parts, _, _ = P.render_pages({"figures": {}, "headings": {}, "sections": []}, ocr, page_methods={1: "ocr"}, whole=True)
    html = parts[0]["html"]
    assert html.startswith('<div class="ocr-layer">') and "MEETING" in html.upper()


def test_the_header_name_is_labelled_as_the_report_name():
    from pathlib import Path
    base = (Path(__file__).parents[1] / "app/render/templates/base.html").read_text()
    assert '<span class="brand-name" data-meta="company">' in base     # "AirPure 300" is no stray number


def test_a_scan_filed_as_a_text_page_still_shows_its_ocr_words_in_the_exact_look():
    # (the reader reads an OCR search layer like any text layer, so the page isn't marked "ocr")
    import pymupdf

    from app.render import pages as P
    from app.v2.ocr_layer import _tesseract as tesseract, add_text_layer
    if not tesseract():
        pytest.skip("no tesseract here")
    src = pymupdf.open()
    p = src.new_page()
    p.insert_text((72, 120), "AGENDA FOR THE MEETING", fontsize=20)
    scan = pymupdf.open()
    sp = scan.new_page(width=p.rect.width, height=p.rect.height)
    sp.insert_image(sp.rect, pixmap=p.get_pixmap(dpi=150))
    ocr, _ = add_text_layer(scan.tobytes())
    assert P.search_layer_only(pymupdf.open(stream=ocr, filetype="pdf")[0])
    parts, _, _ = P.render_pages({"figures": {}, "headings": {}, "sections": []}, ocr, page_methods={1: "text_layer"}, whole=True)
    assert '<div class="ocr-layer">' in parts[0]["html"] and "AGENDA" in parts[0]["html"].upper()


def test_a_few_ocr_words_missing_from_a_picture_page_are_a_note_not_a_block():
    import pymupdf

    from app.v2.build import picture_pages_noted
    from app.v2.ocr_layer import _tesseract as tesseract, add_text_layer
    from app.validation import Issue
    if not tesseract():
        pytest.skip("no tesseract here")
    src = pymupdf.open()
    p = src.new_page()
    p.insert_text((72, 120), "PRESS COVERAGE PLAN FOR THE LAUNCH", fontsize=20)
    scan = pymupdf.open()
    sp = scan.new_page(width=p.rect.width, height=p.rect.height)
    sp.insert_image(sp.rect, pixmap=p.get_pixmap(dpi=150))
    ocr, _ = add_text_layer(scan.tobytes())
    few = Issue("completeness", "blocking", "Page 1: 1 of its 40 words aren't on the web page", page=1, expected="40", actual="39")
    most = Issue("completeness", "blocking", "Page 1: 40 of its 40 words aren't on the web page", page=1, expected="40", actual="0")
    out = picture_pages_noted([few, most], ocr)
    assert [i.severity for i in out] == ["warning", "blocking"]
    text_pdf = src.tobytes()                       # a page with its own visible text: unchanged
    assert picture_pages_noted([few], text_pdf)[0].severity == "blocking"


# ------------------------------------------------------------------ contents only where a document has chapters

def _long_doc(report_type: str, words_per_page: int, pages: int = 20, contents_page: bool = False) -> dict:
    from app.render import site_v2  # noqa: F401
    secs = []
    for k in range(pages):
        blocks = [{"id": f"s{k}m", "type": "page_marker"},
                  {"id": f"s{k}b", "type": "paragraph", "runs": [{"t": " ".join(["word"] * words_per_page)}]}]
        if contents_page and k == 1:
            blocks.append({"id": "toc", "type": "list", "contents": True, "items": []})
        secs.append({"id": f"s{k}", "slug": f"part-{k}", "heading_plain": f"Part {k + 1}", "first_page": k + 1,
                     "pages": [k + 1], "blocks": blocks})
    return {"metadata": {"report_type": report_type, "source_pdf": {"page_count": pages}},
            "figures": {}, "sections": secs, "pages": [{"page": n, "title": ""} for n in range(1, pages + 1)]}


def test_a_long_portfolio_is_one_page_with_no_contents():
    from app.render import site_exact, site_v2
    doc = _long_doc("general", 40)
    assert not site_v2.wants_contents(doc)
    assert site_v2.chapters(doc, None) is None
    assert site_exact.chapters(doc, None, [], 20) is None


def test_a_long_text_document_like_a_handbook_keeps_its_contents():
    from app.render import site_exact, site_v2
    doc = _long_doc("general", 300)
    assert site_v2.wants_contents(doc)
    assert len(site_v2.chapters(doc, None)) == 20
    assert site_exact.chapters(doc, None, [], 20)


def test_a_document_that_prints_its_own_contents_page_keeps_its_contents():
    from app.render import site_v2
    assert site_v2.wants_contents(_long_doc("general", 40, contents_page=True))


def test_a_financial_report_always_keeps_its_contents():
    from app.render import site_v2
    for kind in ("annual_report", "quarterly_results", "investor_presentation", "other"):
        doc = _long_doc(kind, 20)
        assert site_v2.wants_contents(doc) and site_v2.chapters(doc, None), kind
