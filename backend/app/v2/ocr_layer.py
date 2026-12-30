"""A searchable text layer for the pages of a PDF that are only pictures (a scan, a phone-camera
PDF, slides exported as images), read with Tesseract on this server (no page leaves it).

    add_text_layer(pdf_bytes) -> (pdf_bytes, ocr_pages)

Each page with no words of its own is drawn at OCR_DPI, read by Tesseract into a text-only PDF
page (invisible words, each at its place and width), and that page is laid over the original
one. The original picture stays as it is; the words are under it the way OCRmyPDF and scanner
apps leave them, so the v2 reader (pieces, labels, word boxes) reads them like any text layer
(pdf.unseen_origins keeps an invisible layer that holds most of a page's characters: the page's
search layer over its scan). Pages that have text are not touched, so a PDF with real text comes
out byte for byte the same.
"""

from __future__ import annotations

import logging
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor

import pymupdf

log = logging.getLogger(__name__)

OCR_DPI = 300
MAX_SIDE_PX = 5000          # a poster-sized page is drawn smaller: Tesseract slows badly past this
MIN_WORDS = 3               # a page whose layer holds fewer words than this is read with OCR
TIMEOUT = 180


def _workers() -> int:
    return max(1, min(8, (os.cpu_count() or 2)))


def _tesseract() -> str | None:
    from shutil import which
    return which("tesseract")


def needs_ocr(page: pymupdf.Page) -> bool:
    """A page with (almost) no words of its own and something drawn on it: a picture of a page."""
    if len(page.get_text("words", flags=pymupdf.TEXTFLAGS_TEXT)) >= MIN_WORDS:
        return False
    return bool(page.get_images(full=False)) or _draws_anything(page)


def _draws_anything(page: pymupdf.Page) -> bool:
    """Whether the page has a vector path, read one path at a time (page.get_drawings builds every
    path at once, which on a page of vector artwork ran the worker out of memory: pdf.vector_paths)."""
    seen: list[bool] = []
    page.get_cdrawings(callback=lambda _d: seen or seen.append(True))
    return bool(seen)


def _read(binary: str, png: bytes, dpi: int, lang: str) -> bytes:
    env = {**os.environ, "OMP_THREAD_LIMIT": "1"}     # many pages side by side: one thread each
    proc = subprocess.run([binary, "stdin", "stdout", "--dpi", str(dpi), "-l", lang,
                           "-c", "textonly_pdf=1", "pdf"], input=png, capture_output=True,
                          timeout=TIMEOUT, env=env)
    if proc.returncode != 0 or not proc.stdout.startswith(b"%PDF"):
        raise RuntimeError(proc.stderr.decode(errors="replace")[:300])
    return proc.stdout


def _lang(binary: str) -> str:
    """English, plus the Indic and other scripts this server has data for (Tesseract reads a page
    with every language it is given, so only a few likely ones)."""
    try:
        have = set(subprocess.run([binary, "--list-langs"], capture_output=True, timeout=20,
                                  text=True).stdout.split()[1:])
    except Exception:  # noqa: BLE001 - English is always there
        return "eng"
    wanted = [x for x in ("eng", "hin") if x in have]
    return "+".join(wanted or ["eng"])


def add_text_layer(pdf_bytes: bytes, progress=None) -> tuple[bytes, list[int]]:
    """(the PDF with a text layer on each picture-only page, those pages' numbers from 1). No
    Tesseract on the server, or no such page: the PDF unchanged and []. A page Tesseract can't
    read stays as it was (the reader then shows it as its picture)."""
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        todo = [i for i in range(doc.page_count) if needs_ocr(doc[i])]
        binary = _tesseract() if todo else None
        if not todo or not binary:
            if todo:
                log.warning("OCR: %d picture-only pages but no tesseract on this server", len(todo))
            return pdf_bytes, []
        lang = _lang(binary)
        shots: list[tuple[int, bytes, int]] = []
        for i in todo:                                    # PyMuPDF: one thread
            page = doc[i]
            side = max(page.rect.width, page.rect.height) / 72
            dpi = int(min(OCR_DPI, MAX_SIDE_PX / max(side, 1)))
            shots.append((i, page.get_pixmap(dpi=dpi).tobytes("png"), dpi))
        done = 0

        def one(shot: tuple[int, bytes, int]) -> tuple[int, bytes | None]:
            nonlocal done
            i, png, dpi = shot
            try:
                return i, _read(binary, png, dpi, lang)
            except Exception as e:  # noqa: BLE001 - that page stays a picture
                log.warning("OCR failed on page %d: %s", i + 1, e)
                return i, None
            finally:
                done += 1
                if progress:
                    progress(done, len(shots))

        with ThreadPoolExecutor(_workers()) as pool:      # Tesseract: side by side
            read = list(pool.map(one, shots))
        ocr_pages: list[int] = []
        for i, layer in read:
            if not layer:
                continue
            src = pymupdf.open(stream=layer, filetype="pdf")
            try:
                if not src.page_count or not src[0].get_text("words"):
                    continue                              # nothing legible on it
                page = doc[i]
                # (the layer is drawn as the page is shown; a turned page gets it turned back)
                page.show_pdf_page(page.rect, src, 0, rotate=-page.rotation, keep_proportion=False, overlay=True)
                ocr_pages.append(i + 1)
            finally:
                src.close()
        if not ocr_pages:
            return pdf_bytes, []
        return doc.tobytes(garbage=3, deflate=True), ocr_pages
    finally:
        doc.close()
