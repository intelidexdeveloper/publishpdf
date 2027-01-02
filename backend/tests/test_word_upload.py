"""Word files uploaded instead of a PDF (app/convert.py): turned into a PDF, then built like any PDF."""
import io
import json

import pymupdf
import pytest

from app import convert


def _docx() -> bytes:
    docx = pytest.importorskip("docx")
    d = docx.Document()
    d.add_heading("Priya Nair", 0)
    d.add_paragraph("Data analyst, Bengaluru")
    d.add_heading("Experience", 1)
    d.add_paragraph("Built weekly sales dashboards", style="List Bullet")
    t = d.add_table(rows=2, cols=2)
    t.cell(0, 0).text, t.cell(0, 1).text = "Skill", "Years"
    t.cell(1, 0).text, t.cell(1, 1).text = "SQL", "6"
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def test_a_docx_is_known_by_its_content_or_name():
    data = _docx()
    assert convert.is_word(data, "upload.bin")            # a zip holding word/document.xml
    assert convert.is_word(b"anything", "notes.docx")
    assert not convert.is_word(b"%PDF-1.7", "report.pdf")
    assert convert.pdf_name("My CV.docx") == "My CV.pdf"


def test_a_docx_becomes_a_pdf_with_its_title_largest(monkeypatch):
    monkeypatch.setattr(convert.shutil, "which", lambda _n: None)      # without LibreOffice
    pdf = convert.to_pdf(_docx(), "cv.docx")
    assert convert.is_pdf(pdf)
    doc = pymupdf.open(stream=pdf, filetype="pdf")
    text = doc[0].get_text()
    assert "Priya Nair" in text and "Experience" in text and "SQL" in text
    first = doc[0].get_text("dict")["blocks"][0]["lines"][0]["spans"][0]
    assert first["text"] == "Priya Nair" and first["size"] > 20


def test_an_older_doc_without_libreoffice_says_what_to_do(monkeypatch):
    monkeypatch.setattr(convert.shutil, "which", lambda _n: None)
    with pytest.raises(convert.ConvertError, match="save it as .docx"):
        convert.to_pdf(b"\xd0\xcf\x11\xe0 old word", "letter.doc")


def test_a_broken_docx_is_refused_plainly(monkeypatch):
    monkeypatch.setattr(convert.shutil, "which", lambda _n: None)
    with pytest.raises(convert.ConvertError, match="couldn't read this Word file"):
        convert.to_pdf(b"PK\x03\x04 not really a docx", "cv.docx")


from tests.test_pipeline_e2e import admin_client  # noqa: E402,F401 (fixture)


def test_the_upload_form_takes_a_word_file(admin_client):
    client, t, _ = admin_client
    r = client.post(f"/api/tenants/{t.id}/reports/inspect",
                    files={"file": ("Priya Nair CV.docx", _docx(),
                                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document")})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["filename"] == "Priya Nair CV.pdf" and body["page_count"] == 1
    assert body["detected"]["report_type"] == "general"
    assert body["detected"].get("company_name") == "Priya Nair"


def test_the_upload_form_refuses_other_files_plainly(admin_client):
    client, t, _ = admin_client
    r = client.post(f"/api/tenants/{t.id}/reports/inspect", files={"file": ("notes.txt", b"just some text", "text/plain")})
    assert r.status_code >= 400
    # a file that says it's a picture but isn't one
    r = client.post(f"/api/tenants/{t.id}/reports/inspect", files={"file": ("photo.png", b"\x89PNG\r\n\x1a\nbroken", "image/png")})
    assert r.status_code == 422 and "couldn't open this image" in r.text


# ------------------------------------------------------------------ pictures

def _picture(fmt: str, size=(1200, 1600), mode="RGB", exif_turned=False) -> bytes:
    import io
    from PIL import Image, ImageDraw
    im = Image.new(mode, size, "white" if mode != "RGBA" else (255, 255, 255, 0))
    ImageDraw.Draw(im).rectangle((100, 100, 600, 300), fill="black")
    out = io.BytesIO()
    kw = {}
    if exif_turned:
        ex = Image.Exif()
        ex[0x0112] = 6          # "turn 90° to view": a phone held upright
        kw["exif"] = ex
    im.save(out, fmt, **kw)
    return out.getvalue()


def test_a_picture_becomes_a_one_page_pdf_its_own_size():
    import pymupdf
    for fmt in ("PNG", "JPEG", "WEBP"):
        data = _picture(fmt)
        assert convert.is_image(data, f"poster.{fmt.lower()}") and not convert.is_word(data, f"poster.{fmt.lower()}")
        with pymupdf.open(stream=convert.image_to_pdf(data), filetype="pdf") as doc:
            assert doc.page_count == 1
            r = doc[0].rect
            assert round(r.width) == round(1200 * 72 / convert.IMAGE_DPI) and round(r.height) == round(1600 * 72 / convert.IMAGE_DPI)
            assert doc[0].get_images()


def test_a_phone_photo_is_turned_the_way_it_was_held():
    import pymupdf
    with pymupdf.open(stream=convert.image_to_pdf(_picture("JPEG", (1600, 1200), exif_turned=True)), filetype="pdf") as doc:
        assert doc[0].rect.height > doc[0].rect.width          # upright, as taken


def test_a_see_through_picture_and_a_huge_photo_both_work():
    import pymupdf
    with pymupdf.open(stream=convert.image_to_pdf(_picture("PNG", mode="RGBA")), filetype="pdf") as doc:
        assert doc.page_count == 1
    with pymupdf.open(stream=convert.image_to_pdf(_picture("JPEG", (8000, 6000))), filetype="pdf") as doc:
        assert round(doc[0].rect.width) == round(convert.IMAGE_MAX_SIDE * 72 / convert.IMAGE_DPI)


def test_the_upload_form_takes_a_picture(admin_client):
    client, t, _ = admin_client
    r = client.post(f"/api/tenants/{t.id}/reports/inspect", files={"file": ("Summer menu.webp", _picture("WEBP"), "image/webp")})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["filename"] == "Summer menu.pdf" and body["page_count"] == 1


# ------------------------------------------------------------------ the page's title, changed before publishing

@pytest.mark.usefixtures("old_reader")          # (the sample report is built without an AI key)
def test_a_draft_s_title_can_be_changed_and_its_address_follows(admin_client):
    from app import db
    from app.models import ReportVersion
    from app.tenancy import system_context
    from tests.test_pipeline_e2e import drain, upload
    client, t, _ = admin_client
    up = upload(client, t, "acme_q2fy26_results.pdf")
    drain()
    rid, vid = up["report_id"], up["version"]["id"]
    base = f"/api/tenants/{t.id}/reports/{rid}/versions/{vid}"
    # as a v2 build leaves a document that prints no title: the AI's title, its address from it
    with db.session(system_context()) as s:
        v = s.get(ReportVersion, vid)
        schema = json.loads(json.dumps(v.schema_json))
        schema["metadata"].update({"printed": {"year": False, "period": False, "in_title": False},
                                   "title": "Flat Possession Letter", "title_source": "ai", "site_path": "/flat-possession-letter/"})
        v.schema_json = schema
    got = client.get(base).json()
    assert got["doc_title"] == {"title": "Flat Possession Letter", "source": "ai", "editable": True}
    r = client.put(f"{base}/title", json={"title": "  Possession   Letter, The Sanctuary "})
    assert r.status_code == 200, r.text
    with db.session(system_context()) as s:
        m = s.get(ReportVersion, vid).schema_json["metadata"]
    assert m["title"] == "Possession Letter, The Sanctuary" and m["title_source"] == "person"
    assert m["site_path"] == "/possession-letter-the-sanctuary/"
    assert client.get(base).json()["status"] == "processing"           # the page is built again with it
    assert client.put(f"{base}/title", json={"title": ""}).status_code == 422
