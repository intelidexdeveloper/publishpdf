"""Word files uploaded instead of a PDF (app/convert.py): turned into a PDF, then built like any PDF."""
import io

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
    r = client.post(f"/api/tenants/{t.id}/reports/inspect", files={"file": ("photo.png", b"\x89PNG\r\n", "image/png")})
    assert r.status_code >= 400
