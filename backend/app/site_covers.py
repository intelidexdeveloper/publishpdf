"""The pictures of a report site's own pages: each report's cover (page 1 of its PDF, as printed) and
the card shown when the site's address is shared.

Made from page images the build already stored, never by opening the PDF: a rebuild runs inside a
publish or a settings save, and must stay quick. A report with no stored image simply has no cover
(its place on the page is filled with its title)."""

from __future__ import annotations

import hashlib
import io
import json
import logging

from app import storage
from app.render import theme as theming
from app.tenancy import Context

log = logging.getLogger(__name__)

COVER_WIDTH = 720                    # sharp at the 360 px the home page shows it at
SHARE_SIZE = (1200, 630)             # the size link previews are drawn at
NEW_CARDS = 12                       # report cards drawn in one rebuild at most (the next one draws more)

_CARDS: set[tuple[str, str]] = set()                    # report cards known to be stored
_SIZES: dict[tuple[str, str], tuple[int, int]] = {}     # a stored cover never changes: read once per process


def cover_key(sha: str) -> str:
    return f"sources/{sha}/cover-{COVER_WIDTH}.webp"


def _read(ctx: Context, key: str) -> bytes | None:
    try:
        return storage.get(ctx, key)
    except Exception:  # noqa: BLE001 - not stored, or storage has a bad moment: no picture this time
        return None


def cover(ctx: Context, sha: str) -> dict | None:
    """{key, w, h} of the report's cover, made once per PDF from its stored first page; the small
    list thumbnail until that page is stored; None with neither."""
    from PIL import Image

    from app.reports import pdf_page_key, thumb_key
    key = cover_key(sha)
    memo = (str(ctx.tenant_id), key)
    if memo in _SIZES:
        w, h = _SIZES[memo]
        return {"key": key, "w": w, "h": h}
    try:
        if data := _read(ctx, key):
            size = Image.open(io.BytesIO(data)).size
        elif data := _read(ctx, pdf_page_key(sha, 1)):
            im = Image.open(io.BytesIO(data)).convert("RGB")
            im.thumbnail((COVER_WIDTH, COVER_WIDTH * 2), Image.LANCZOS)
            buf = io.BytesIO()
            im.save(buf, "WEBP", quality=80, method=4)
            storage.put(ctx, key, buf.getvalue(), "image/webp")
            size = im.size
        elif data := _read(ctx, thumb_key(sha)):
            w, h = Image.open(io.BytesIO(data)).size
            return {"key": thumb_key(sha), "w": w, "h": h}      # (not kept: the real one may come)
        else:
            return None
    except Exception:  # noqa: BLE001 - a picture must never stop a publish
        log.exception("couldn't make the cover for %s", sha[:12])
        return None
    if len(_SIZES) > 5000:
        _SIZES.clear()
    _SIZES[memo] = size
    return {"key": key, "w": size[0], "h": size[1]}


def share_card(ctx: Context, theme: dict, key: str) -> bytes | None:
    """The newest report's cover on the workspace's own colours, as a JPEG (every link preview
    reads one). A portrait page used as it is would be cropped to its middle."""
    from PIL import Image

    data = _read(ctx, key)
    if data is None:
        return None
    try:
        page = Image.open(io.BytesIO(data)).convert("RGB")
        colors = theming.page_colors(theme)
        w, h = SHARE_SIZE
        ramp = Image.linear_gradient("L").rotate(90).resize(SHARE_SIZE)
        card = Image.composite(Image.new("RGB", SHARE_SIZE, colors["hero-b"][0]),
                               Image.new("RGB", SHARE_SIZE, colors["hero-a"][0]), ramp)
        scale = min((h - 80) / page.height, (w - 160) / page.width)
        page = page.resize((max(1, round(page.width * scale)), max(1, round(page.height * scale))), Image.LANCZOS)
        card.paste(page, ((w - page.width) // 2, (h - page.height) // 2))
        buf = io.BytesIO()
        card.save(buf, "JPEG", quality=84, optimize=True)
        return buf.getvalue()
    except Exception:  # noqa: BLE001
        log.exception("couldn't make the share picture")
        return None


def report_card(ctx: Context, theme: dict, sha: str, cover: dict, *, make: bool) -> dict | None:
    """{key, name} of the card shown when one report's address is shared: its cover on the workspace's
    colours. Drawn once per PDF and colours; `make`: False only finds one already drawn."""
    colors = theming.page_colors(theme)
    mark = hashlib.sha256(json.dumps([sha, cover["key"], str(colors["hero-a"][0]), str(colors["hero-b"][0])]).encode()).hexdigest()[:12]
    name = f"share-{mark}.jpg"
    key = f"sources/{sha}/{name}"
    memo = (str(ctx.tenant_id), key)
    try:
        if memo not in _CARDS and not storage.exists(ctx, key):
            card = share_card(ctx, theme, cover["key"]) if make else None
            if card is None:
                return None
            storage.put(ctx, key, card, "image/jpeg")
            if len(_CARDS) > 5000:
                _CARDS.clear()
            _CARDS.add(memo)
            return {"key": key, "name": name, "new": True}
        _CARDS.add(memo)
    except Exception:  # noqa: BLE001 - a picture must never stop a publish
        log.exception("couldn't make the share picture for %s", sha[:12])
        return None
    return {"key": key, "name": name}
