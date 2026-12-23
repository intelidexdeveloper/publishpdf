"""What a search result and a shared link say about a page: its description, as whole phrases (never
one that trails off in "…"), and the picture shown with it. Used when a page is built (crawl_v2,
site_index, story) and when one is served, so pages published earlier are put right too."""

from __future__ import annotations

import html
import json
import re

DESCRIPTION_MAX = 155
DESCRIPTION_MIN = 50

# Words a phrase can't end on: what they lead to was left out.
_LEADS_ON = frozenset("""a an the and or but nor of to in on at by for from with into over under than as is are was were be been
    being has have had that which who whose its their our this these those between around about approximately nearly
    up down grew rose fell stood reached against versus vs via per through during across upto till until""".split())
_ELLIPSIS = re.compile(r"\s*(?:…|\.\.\.)\s*")
# A phrase that stops at a word that leads on ("volume growth of, in the"): figures were left out.
_GAP = re.compile(r"\b(?:of|to|by|from|with|than|the|and|at|in|for)[.,;](?=\s|$)")
_SENTENCE = re.compile(r"(?<=[.!?])\s+")


def closed(text: str) -> str:
    """The words without the ones that lead on to something no longer there ("Revenue grew by" ->
    "Revenue")."""
    words = text.rstrip(" ,;:-–—·&(/").split()
    while words and words[-1].lower().strip(",;:.") in _LEADS_ON:
        words.pop()
    return " ".join(words).rstrip(" ,;:-–—·&(/")


def is_label(text: str) -> bool:
    """Whether these words are a label of their own ("Net Revenue:"), not a piece of a sentence whose
    figures were left out ("crore in", "EBITDA rose to")."""
    x = text.strip(" ,;:-–—·&(/.")
    return bool(x) and not x[0].islower() and closed(x) == x and len(x.split()) <= 8


def fit(text: str, n: int = DESCRIPTION_MAX) -> str:
    """At most `n` characters: up to the last whole sentence that says enough, else up to the last
    comma or word it can stop at. Never an ellipsis."""
    text = " ".join(text.split())
    if len(text) <= n:
        return text
    cut = text[: n + 1]
    ends = [m.start() for m in re.finditer(r"(?<=[.!?])\s", cut)]
    if ends and ends[-1] >= DESCRIPTION_MIN:
        return cut[: ends[-1]].strip()
    cut = cut[:n].rsplit(" ", 1)[0]
    comma = cut.rfind(", ")
    if comma >= n * 0.6:
        cut = cut[:comma]
    return closed(cut)


def about(name: str) -> str:
    """What a page is, for one whose own sentences say too little without their figures."""
    return fit(f"Read {name} online, as a web page you can search.")


def enough(text: str, name: str) -> str:
    """`text`, with what the page is after it when it says too little on its own."""
    if len(text) >= DESCRIPTION_MIN or not name:
        return text
    more = about(name)
    both = f"{text}{'' if re.search(r'[.!?]$', text) else '.'} {more}" if text else more
    return both if len(both) <= DESCRIPTION_MAX else more


def plain(text: str, name: str = "") -> str:
    """A description written before with "…" in it, as whole sentences: its own complete ones, and
    what the page is (`name`, its title) when they say too little. Without a name, its phrases, each
    ended where it can end."""
    if "…" not in text and "..." not in text and not (name and _GAP.search(text)):
        return text
    parts = _ELLIPSIS.split(" ".join(text.split()))
    whole, phrases = [], []
    for k, part in enumerate(parts):
        sents = [x for x in _SENTENCE.split(part.lstrip(" .,;:") if k else part) if x]
        for j, x in enumerate(sents):
            broken = k < len(parts) - 1 and j == len(sents) - 1 and not re.search(r"[.!?]$", x)
            x = closed(x) if broken else x
            broken = broken or bool(name and _GAP.search(x)) or (k > 0 and j == 0 and x[:1].islower())    # (the rest of a sentence)
            if not x:
                continue
            phrases.append(x)
            if not broken:
                whole.append(x)
    text = " ".join(whole)
    if name:
        return fit(enough(text, name))
    if len(text) < DESCRIPTION_MIN:
        text = " ".join(x if re.search(r"[.!?:]$", x) else x + "." for x in phrases)
    return fit(text)


_META = re.compile(r'(<meta (?:name="description"|property="og:description") content=")([^"]*)(">)')
_LD = re.compile(r'(<script type="application/ld\+json">)(.*?)(</script>)', re.S)
_LD_TEXT = re.compile(r'("description"\s*:\s*)("(?:[^"\\]|\\.)*")')


def descriptions(page: str) -> str:
    """The page with its description (its meta tags and its structured data) free of "…"."""
    title = re.search(r"<title>(.*?)</title>", page.split("</head>", 1)[0], re.S)
    name = html.unescape(title[1]).strip() if title else ""

    def meta(m: re.Match) -> str:
        return m[1] + html.escape(plain(html.unescape(m[2]), name), quote=True) + m[3]

    def said(m: re.Match) -> str:
        return m[1] + json.dumps(plain(json.loads(m[2]), name), ensure_ascii=False).replace("</", "<\\/")
    page = _META.sub(meta, page, count=2)
    return _LD.sub(lambda m: m[1] + _LD_TEXT.sub(said, m[2]) + m[3], page)


def picture(page: str, href: str, *, size: tuple[int, int] | None = None) -> str:
    """The page with `href` as the picture its shared link shows, unless it names one already."""
    head = page.split("</head>", 1)[0]
    if 'property="og:image"' in head:
        return page
    title = re.search(r"<title>(.*?)</title>", head, re.S)
    href = html.escape(href, quote=True)
    tags = [f'<meta property="og:image" content="{href}">']
    if size:
        tags += [f'<meta property="og:image:width" content="{size[0]}">', f'<meta property="og:image:height" content="{size[1]}">']
    if title:
        alt = title[1].strip().replace('"', "&quot;")
        tags.append(f'<meta property="og:image:alt" content="{alt}">')
    tags.append(f'<meta name="twitter:image" content="{href}">')
    new = head.replace('<meta name="twitter:card" content="summary">', '<meta name="twitter:card" content="summary_large_image">', 1)
    return new + "\n".join(tags) + "\n" + page[len(head):]
