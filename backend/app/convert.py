"""Word files in: a .docx (or .doc, .odt, .rtf) uploaded instead of a PDF becomes a PDF first,
and from there it is built like any other PDF.

- LibreOffice (soffice, installed in the server image) converts it with its own look: fonts,
  spacing, pictures and page breaks as Word lays them out.
- Without LibreOffice, a .docx is still read: mammoth turns it into plain HTML (its headings,
  lists, tables, links and pictures) and PyMuPDF lays that out as A4 pages. The look is simpler,
  the structure the same.

Pictures in: a PNG, JPEG or WebP image (a poster, a phone photo of a page, a screenshot) becomes
a one-page PDF of that picture, turned the right way up and the size it prints at. Its words are
read with OCR when it is built (app.v2.ocr_layer), as for any scanned page, so they can be
selected and searched on the web page.

Only Word's own formats and those pictures are accepted; anything else is refused with a plain message.
"""

from __future__ import annotations

import io
import logging
import os
import shutil
import subprocess
import tempfile
import zipfile

log = logging.getLogger(__name__)

WORD_EXTENSIONS = (".docx", ".doc", ".odt", ".rtf")
TIMEOUT = 120                     # seconds for LibreOffice to convert one file

IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp")
IMAGE_DPI = 150                   # a picture's pixels per inch on its PDF page (its printed size)
IMAGE_MAX_PIXELS = 50_000_000
IMAGE_MAX_SIDE = 4000             # a larger photo is scaled down to this many pixels on its long side

NOT_WORD = "That isn't a PDF, a Word file or an image. Upload a PDF, a Word document (.docx), or a PNG, JPEG or WebP image."
NOT_IMAGE = "We couldn't open this image. Save it again as PNG or JPEG and upload that."
NOT_READ = ("We couldn't read this Word file. Open it in Word and save it again as .docx, or "
            "export it as a PDF and upload that.")
OLD_WORD = ("This is an older Word file (.doc). Open it in Word and save it as .docx, or export it "
            "as a PDF, and upload that.")


class ConvertError(Exception):
    pass


def is_pdf(data: bytes) -> bool:
    return data[:1024].lstrip().startswith(b"%PDF")


def is_word(data: bytes, filename: str | None) -> bool:
    """A Word-like file by its name, or a .docx by its content (a zip holding word/document.xml)."""
    name = (filename or "").lower()
    if name.endswith(WORD_EXTENSIONS):
        return True
    if data[:2] == b"PK":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                return "word/document.xml" in z.namelist()
        except zipfile.BadZipFile:
            return False
    return False


def is_image(data: bytes, filename: str | None) -> bool:
    """A PNG, JPEG or WebP picture, by its content (or, failing that, its name)."""
    if data[:8] == b"\x89PNG\r\n\x1a\n" or data[:3] == b"\xff\xd8\xff" or (data[:4] == b"RIFF" and data[8:12] == b"WEBP"):
        return True
    return (filename or "").lower().endswith(IMAGE_EXTENSIONS)


def image_to_pdf(data: bytes) -> bytes:
    """The picture as a one-page PDF: turned the way the camera says it was held, the page the
    size the picture prints at (IMAGE_DPI), a very large photo scaled down (IMAGE_MAX_SIDE)."""
    from PIL import Image, ImageOps
    import pymupdf
    try:
        with Image.open(io.BytesIO(data)) as im:
            # (a JPEG can be read smaller to begin with; a small file can hold an enormous picture,
            # which takes 4 bytes of memory a pixel)
            shrink = max(1.0, max(im.size) / IMAGE_MAX_SIDE)
            im.draft(None, (int(im.width / shrink), int(im.height / shrink)))
            if im.width * im.height > IMAGE_MAX_PIXELS:
                raise ConvertError(f"This picture is {im.width} × {im.height} pixels, which is too large. "
                                   "Save a smaller copy and upload that.")
            im.load()
            im = ImageOps.exif_transpose(im)
            if im.mode not in ("RGB", "L"):
                # (a see-through background is printed on white, as on paper)
                rgba = im.convert("RGBA")
                bg = Image.new("RGB", rgba.size, "white")
                bg.paste(rgba, mask=rgba.split()[-1])
                im = bg
            if max(im.size) > IMAGE_MAX_SIDE:
                im.thumbnail((IMAGE_MAX_SIDE, IMAGE_MAX_SIDE))
            w, h = im.size
            out = io.BytesIO()
            # (a photo stays a JPEG; a drawing or screenshot stays sharp as PNG)
            fmt = "JPEG" if (data[:3] == b"\xff\xd8\xff") else "PNG"
            im.save(out, fmt, **({"quality": 92} if fmt == "JPEG" else {"optimize": True}))
    except ConvertError:
        raise
    except Exception as e:  # noqa: BLE001 - not a picture Pillow can open
        raise ConvertError(NOT_IMAGE) from e
    doc = pymupdf.open()
    page = doc.new_page(width=w * 72 / IMAGE_DPI, height=h * 72 / IMAGE_DPI)
    page.insert_image(page.rect, stream=out.getvalue())
    pdf = doc.tobytes(garbage=3, deflate=True)
    doc.close()
    return pdf


def pdf_name(filename: str | None) -> str:
    base = os.path.basename(filename or "document")
    stem = base.rsplit(".", 1)[0] if "." in base else base
    return f"{stem or 'document'}.pdf"


def to_pdf(data: bytes, filename: str | None) -> bytes:
    """The Word file as a PDF (ConvertError with a plain message when it can't be read)."""
    ext = os.path.splitext((filename or "").lower())[1] or ".docx"
    if ext not in WORD_EXTENSIONS:
        ext = ".docx"
    if soffice := shutil.which("soffice") or shutil.which("libreoffice"):
        try:
            return _libreoffice(soffice, data, ext)
        except ConvertError:
            if ext != ".docx":
                raise
            log.warning("LibreOffice couldn't convert a .docx; reading it without LibreOffice")
    if ext != ".docx":
        raise ConvertError(OLD_WORD if ext == ".doc" else NOT_READ)
    return _docx_via_html(data)


def _libreoffice(soffice: str, data: bytes, ext: str) -> bytes:
    with tempfile.TemporaryDirectory(prefix="ppdf-word-") as d:
        src = os.path.join(d, "in" + ext)
        with open(src, "wb") as f:
            f.write(data)
        # its own profile each time: two conversions at once would otherwise share (and lock) one
        profile = "file://" + os.path.join(d, "profile")
        try:
            proc = subprocess.run([soffice, f"-env:UserInstallation={profile}", "--headless", "--norestore",
                                   "--convert-to", "pdf", "--outdir", d, src],
                                  capture_output=True, timeout=TIMEOUT, env={**os.environ, "HOME": d})
        except (subprocess.TimeoutExpired, OSError) as e:
            log.warning("LibreOffice conversion failed: %s", type(e).__name__)
            raise ConvertError(NOT_READ) from None
        out = os.path.join(d, "in.pdf")
        if proc.returncode != 0 or not os.path.exists(out):
            log.warning("LibreOffice conversion failed (exit %s)", proc.returncode)
            raise ConvertError(NOT_READ)
        with open(out, "rb") as f:
            pdf = f.read()
    if not is_pdf(pdf):
        raise ConvertError(NOT_READ)
    return pdf


# Plain, readable pages: what the web page's design replaces anyway.
_CSS = """
* { font-family: sans-serif; }
body { font-size: 11pt; line-height: 1.45; }
h1 { font-size: 22pt; margin: 0 0 8pt; }
h1.doc-title { font-size: 28pt; }
p.doc-subtitle { font-size: 13pt; color: #444; }
h2 { font-size: 16pt; margin: 14pt 0 6pt; }
h3 { font-size: 13pt; margin: 12pt 0 4pt; }
h4, h5, h6 { font-size: 11.5pt; margin: 10pt 0 4pt; }
p { margin: 0 0 7pt; }
ul, ol { margin: 0 0 7pt 18pt; }
li { margin: 0 0 3pt; }
table { border-collapse: collapse; margin: 6pt 0 10pt; }
td, th { border: 0.5pt solid #888; padding: 3pt 5pt; vertical-align: top; }
th { font-weight: bold; }
img { max-width: 100%; }
a { color: #1a4fb4; }
"""


# Word's Title is the document's name (a resume's "Priya Nair"): kept as its largest line, not
# dropped to body text, which mammoth does with styles it has no rule for.
_STYLE_MAP = """
p[style-name='Title'] => h1.doc-title:fresh
p[style-name='Subtitle'] => p.doc-subtitle:fresh
"""


def _docx_via_html(data: bytes) -> bytes:
    import mammoth
    import pymupdf

    images: dict[str, bytes] = {}

    def keep(image) -> dict[str, str]:
        with image.open() as f:
            raw = f.read()
        ext = (image.content_type or "image/png").split("/")[-1].replace("jpeg", "jpg")
        name = f"img{len(images) + 1}.{ext}"
        images[name] = raw
        return {"src": name}

    try:
        html = mammoth.convert_to_html(io.BytesIO(data), convert_image=mammoth.images.img_element(keep),
                                       style_map=_STYLE_MAP).value
    except Exception:  # noqa: BLE001 - not a .docx mammoth can read
        log.warning("mammoth couldn't read a .docx", exc_info=True)
        raise ConvertError(NOT_READ) from None
    if not html.strip():
        raise ConvertError("This Word file has no text or pictures in it.")
    archive = pymupdf.Archive()
    for name, raw in images.items():
        archive.add(raw, name)
    story = pymupdf.Story(html=f"<html><body>{html}</body></html>", user_css=_CSS, archive=archive)
    out = io.BytesIO()
    writer = pymupdf.DocumentWriter(out)
    page, margin = pymupdf.paper_rect("a4"), 56
    where = page + (margin, margin, -margin, -margin)
    more = True
    while more:
        dev = writer.begin_page(page)
        more, _ = story.place(where)
        story.draw(dev)
        writer.end_page()
    writer.close()
    pdf = out.getvalue()
    if not is_pdf(pdf):
        raise ConvertError(NOT_READ)
    return pdf
