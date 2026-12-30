"""The report site's own pages: its home page, /archive/, sitemap.xml, robots.txt and llms.txt.

What a reader and a crawler need from them is the same: which reports there are, what each is
called, the period it covers, when it was added, what is inside the newest one, and a plain link to
each. The structured data repeats only what the pages show."""

from __future__ import annotations

import json
from datetime import date

from markupsafe import Markup

from app.render import social

DESIGN = 4                  # bump when these pages change: live sites are rebuilt once (domain_jobs.refresh_sites)
HOME_EARLIER = 9            # earlier reports on the home page; every report is on /archive/
HOME_CHAPTERS = 6           # of the newest report's own pages, listed under it
TITLE_MAX, DESCRIPTION_MAX = 65, 155
INVESTOR_TYPES = ("quarterly_results", "investor_presentation", "annual_report")

# The archive's rows (also laid into a report's design preview, so they carry no page-wide rules).
LIST_CSS = """
.sx-lead{max-width:62ch;margin:0;color:var(--c-muted);font-size:1.12em}
/* (each fact brings the dot before it; the one that starts a line is clipped away) */
.sx-facts{display:flex;flex-wrap:wrap;gap:2px 0;margin:0 0 0 -1.3em;clip-path:inset(0 0 0 1.2em);color:var(--c-muted);font-size:.92em}
.sx-facts>span{position:relative;padding-left:1.3em}
.sx-facts>span::before{content:"\\00b7";position:absolute;left:.52em}
.sx-rows,.sx-shelf{list-style:none;margin:0;padding:0}
.sx-item{position:relative}
.sx-art{display:grid;place-items:center;background:var(--c-surface);border:1px solid var(--c-border);overflow:hidden}
.sx-art img{border-radius:3px;box-shadow:0 0 0 1px rgba(16,24,40,.08),0 10px 24px -12px rgba(16,24,40,.45)}
.sx-nocover{display:grid;align-content:end;width:100%;max-width:210px;aspect-ratio:1/1.414;padding:14px;border-radius:3px;color:#fff;font:700 .9em/1.25 var(--font-heading);background:linear-gradient(145deg,var(--c-hero-a),var(--c-hero-b))}
.sx-nocover>span{max-height:6.25em;overflow:hidden}
.sx-name{margin:0 0 .25em;font-size:1.15em;line-height:1.3;letter-spacing:-.01em}
.sx-name a{color:var(--c-text);text-decoration:none}
.sx-name a::after{content:"";position:absolute;inset:0;border-radius:12px}
.sx-item:hover .sx-name a{color:var(--c-link);text-decoration:underline}
.sx-name a:focus-visible{outline:0}.sx-name a:focus-visible::after{outline:3px solid var(--c-focus);outline-offset:3px}
.sx-pdf{position:relative;z-index:1;width:fit-content;margin:.5em 0 0;font-size:.92em;font-weight:600}
.sx-rows{margin-top:32px;border-top:1px solid var(--c-border)}
.sx-rows .sx-item{display:grid;grid-template-columns:84px minmax(0,1fr);gap:20px;align-items:center;padding:18px 0;border-bottom:1px solid var(--c-border)}
.sx-rows .sx-art{width:84px;height:96px;border-radius:8px}
.sx-rows .sx-art img{max-width:62px;max-height:78px;width:auto;height:auto}
.sx-rows .sx-nocover{width:55px;padding:6px;font-size:.45em}
"""

CSS = LIST_CSS + """
.site-index.wrap{padding:clamp(40px,6vw,72px) 24px 0}
.site-page{background:var(--c-background);min-height:100vh;display:flex;flex-direction:column}
.site-page main{flex:1}
.site-page .site-footer{margin-top:clamp(56px,8vw,96px)}.site-page .site-footer p{margin:0 0 .6em;color:var(--c-muted)}
.site-page .site-footer .official{color:var(--c-text)}.site-page .site-footer nav{margin:1em 0 0}
.sx-intro{padding-top:clamp(40px,6vw,72px);padding-bottom:clamp(24px,3.5vw,40px)}
.sx-intro h1{margin:0 0 .35em;font-size:clamp(2em,4.4vw,3.1em)}.sx-intro h1 span{color:var(--c-muted);font-weight:600}
.sx-latest{display:grid;grid-template-columns:minmax(0,1.25fr) minmax(0,.75fr);gap:clamp(28px,5vw,72px);align-items:center;overflow:hidden;
  padding:clamp(24px,4.5vw,64px);border-radius:24px;color:#fff;
  background:radial-gradient(900px 480px at 95% -20%,color-mix(in srgb,var(--c-hero-glow) 60%,transparent),transparent 62%),linear-gradient(145deg,var(--c-hero-a),var(--c-hero-b))}
.sx-latest a:focus-visible{outline-color:#fff}
.sx-eyebrow{display:flex;flex-wrap:wrap;gap:4px 12px;margin:0 0 14px;font-weight:650;color:rgba(255,255,255,.86)}
.sx-eyebrow span{padding:0 10px;border:1px solid rgba(255,255,255,.34);border-radius:999px;font-size:.88em;line-height:1.8}
.sx-latest h2{margin:0 0 .35em;font-size:clamp(1.9em,4vw,3em);line-height:1.08;letter-spacing:-.025em;overflow-wrap:anywhere}
.sx-latest h2 a{color:#fff;text-decoration:none}.sx-latest h2 a:hover{text-decoration:underline;text-decoration-thickness:2px}
.sx-latest .sx-facts{color:rgba(255,255,255,.78)}
.sx-actions{display:flex;flex-wrap:wrap;gap:12px;margin:28px 0 0}
.sx-latest .btn{background:rgba(255,255,255,.1);color:#fff;border-color:rgba(255,255,255,.3);box-shadow:none}
.sx-latest .btn:hover{background:rgba(255,255,255,.18);border-color:rgba(255,255,255,.5)}
.sx-latest .btn-primary,.sx-latest .btn-primary:hover{background:var(--c-hero-btn);color:var(--c-secondary-ink);border-color:var(--c-hero-btn)}
.sx-inside{margin-top:36px;padding-top:20px;border-top:1px solid rgba(255,255,255,.2)}
.sx-inside h3{margin:0 0 .5em;font-size:1em;letter-spacing:0;color:rgba(255,255,255,.78);font-weight:600}
.sx-inside ul{list-style:none;margin:0;padding:0;display:grid;gap:4px 28px;grid-template-columns:repeat(auto-fit,minmax(min(100%,230px),1fr))}
.sx-inside a{display:block;padding:5px 0;color:#fff;text-decoration-color:rgba(255,255,255,.4)}.sx-inside a:hover{text-decoration-color:#fff}
.sx-latest-cover{justify-self:center;display:block;max-width:360px}
.sx-latest-cover img{width:auto;max-height:520px;border-radius:6px;box-shadow:0 0 0 1px rgba(255,255,255,.14),0 40px 72px -28px rgba(0,0,0,.65);transition:transform .25s}
.sx-latest-cover:hover img{transform:translateY(-4px)}
.sx-latest-cover .sx-nocover{width:260px;max-width:100%;padding:24px;font-size:1.3em;background:rgba(255,255,255,.1);border:1px solid rgba(255,255,255,.24)}
.sx-more{padding-top:clamp(48px,6vw,80px)}.sx-more>h2{margin-bottom:.8em}
.sx-more>nav{margin-top:36px}
.sx-shelf{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,250px),1fr));gap:36px 24px}
.sx-shelf .sx-art{height:280px;padding:22px;margin-bottom:14px;border-radius:14px}
.sx-shelf .sx-art img{max-height:236px;width:auto;max-width:100%}
.sx-shelf .sx-nocover{width:166px}
@media (max-width:820px){.sx-latest{grid-template-columns:1fr;border-radius:18px}
  .sx-latest-cover{order:-1;justify-self:start;max-width:min(46vw,200px)}.sx-latest-cover .sx-nocover{width:150px;padding:14px;font-size:1em}}
@media (max-width:640px){.site-index.wrap{padding-left:16px;padding-right:16px}.sx-shelf{grid-template-columns:repeat(2,minmax(0,1fr));gap:28px 14px}.sx-shelf .sx-art{height:200px;padding:14px}.sx-shelf .sx-art img{max-height:170px}.sx-shelf .sx-nocover{width:112px;padding:10px;font-size:.75em}}
"""


def _day(iso: str | None) -> str:
    if not iso:
        return ""
    d = date.fromisoformat(iso)
    return f"{d.day} {d:%B %Y}"


def _cut(text: str, n: int) -> str:
    return social.fit(text, n)


def kind_word(reports: list[dict], mixed: bool = False) -> str:
    """What the site holds: "reports" for a site of several companies' reports (named after the
    workspace), "investor reports" once one is a results, annual or investor document (or nothing
    says otherwise), "publications" for a site of general documents."""
    if mixed or len({r.get("company") for r in reports if r.get("company")}) > 1:
        return "reports"
    kinds = {r.get("report_type") for r in reports} - {None}
    return "publications" if kinds and not kinds.intersection(INVESTOR_TYPES) else "investor reports"


def named(r: dict, company: str) -> dict:
    """The words a list shows for a report, from its period and title (docmeta.listing_labels): the
    title with the period beside it, or both as one name for a document named by its kind."""
    period, title = (r.get("period_label") or "").strip(), (r.get("type_label") or "").strip()
    if not title:
        period, title = "", period or r.get("company") or company
    elif r.get("kind_named") and period:
        period, title = "", f"{period} {title}"
    return {**r, "title": title, "period": period, "name": f"{period} {title}".strip(), "added": _day(r.get("lastmod"))}


def _script(graph: list[dict]) -> Markup:
    return Markup(json.dumps({"@context": "https://schema.org", "@graph": graph}, ensure_ascii=False).replace("</", "<\\/"))


def _graph(origin: str, company: str, reports: list[dict], *, path: str, name: str, description: str,
           logo_src: str | None, newest: str | None, image: str | None) -> list[dict]:
    """The company, the site, this page and its reports in the order shown. A report's @id is the one
    its own page uses, so the two describe one thing."""
    org = {"@type": "Organization", "@id": f"{origin}/#org", "name": company, "url": f"{origin}/"}
    if logo_src:
        org["logo"] = logo_src
    items = []
    for i, r in enumerate(reports, 1):
        item = {"@type": "Report", "@id": f"{r['path']}#report", "name": f"{company} {r['name']}", "url": r["path"],
                "inLanguage": "en", "publisher": {"@id": f"{origin}/#org"}}
        if r.get("lastmod"):
            item["dateModified"] = r["lastmod"]
        if r.get("cover"):
            item["image"] = r["cover"]["href"]
        if r.get("pdf"):
            item["encoding"] = {"@type": "MediaObject", "encodingFormat": "application/pdf", "contentUrl": r["pdf"]}
        items.append({"@type": "ListItem", "position": i, "item": item})
    page = {"@type": "CollectionPage", "@id": f"{origin}{path}#webpage", "url": f"{origin}{path}", "name": name,
            "description": description, "inLanguage": "en", "isPartOf": {"@id": f"{origin}/#website"},
            "about": {"@id": f"{origin}/#org"}}
    if newest:
        page["dateModified"] = newest
    if image:
        page["primaryImageOfPage"] = {"@type": "ImageObject", "url": image}
    if items:
        page["mainEntity"] = {"@type": "ItemList", "numberOfItems": len(items), "itemListElement": items}
    graph = [org, {"@type": "WebSite", "@id": f"{origin}/#website", "url": f"{origin}/", "name": f"{company} {kind_word(reports)}",
                   "inLanguage": "en", "publisher": {"@id": f"{origin}/#org"}}, page]
    if path != "/":
        graph.append({"@type": "BreadcrumbList", "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": company, "item": f"{origin}/"},
            {"@type": "ListItem", "position": 2, "name": "Report archive", "item": f"{origin}{path}"}]})
    return graph


def pages(company: str, reports: list[dict], *, env, common: dict, origin: str, logo_src: str | None,
          share: dict | None, mixed: bool = False) -> dict[str, bytes]:
    """index.html and archive/index.html. `reports`: newest first, as reports.rebuild_site lists them.
    `mixed`: several companies' reports, the site named after the workspace (`company`)."""
    shown = [named(r, company) for r in reports]
    if mixed:
        for r in shown:
            own = str(r.get("company") or "")
            r["by"] = own if own and own.lower() not in r["title"].lower() else ""
    kind = kind_word(shown, mixed)
    latest = {**shown[0], "chapters": (shown[0].get("chapters") or [])[:HOME_CHAPTERS]} if shown else None
    earlier = shown[1:1 + HOME_EARLIER]
    newest = max((r["lastmod"] for r in shown if r.get("lastmod")), default=None)
    site_name = f"{company} {kind}"
    alternates = [{"type": "text/plain", "href": f"{origin}/llms.txt", "title": "Index for AI assistants"}]
    common = {k: v for k, v in common.items() if k != "jsonld"} | {
              "css": Markup(str(common["css"]) + CSS), "files": True, "og_type": "website", "og_site_name": site_name,
              "alternates": alternates, "og_cover": share}

    title = f"{site_name}: {latest['name']}" if latest else site_name
    count = f"{len(shown)} reports, newest" if len(shown) > 1 else "Latest"
    home_words = _cut(f"Read {site_name} online. {count}: {latest['name']}. Web pages you can search, with the original PDF to download."
                      if latest else f"{site_name}, readable on the web.", DESCRIPTION_MAX)
    lead = "Read each report as a web page, on any screen, or download the original PDF."
    archive_words = _cut(f"All {len(shown)} reports published here by {company}, newest first, each as a web page and the original PDF."
                         if len(shown) > 1 else f"All reports published here by {company}, each as a web page and the original PDF.",
                         DESCRIPTION_MAX)
    page = dict(path="/", name=site_name, description=home_words)
    home = env.get_template("home.html").render(
        **common, kind=kind, lead=lead, latest=latest, earlier=earlier, total=len(shown),
        page_title=title if len(title) <= TITLE_MAX else site_name, description=home_words, canonical_path="/",
        jsonld=_script(_graph(origin, company, shown[:1 + HOME_EARLIER], **page, logo_src=logo_src, newest=newest,
                              image=latest["cover"]["href"] if latest and latest.get("cover") else None)))
    archive = env.get_template("index.html").render(
        **common, heading=f"{company} report archive", lead="Newest first. Open a report as a web page, or download its original PDF.",
        reports=shown, page_title=f"Report archive · {company}", description=archive_words, canonical_path="/archive/",
        jsonld=_script(_graph(origin, company, shown, path="/archive/", name=f"Report archive · {company}", description=archive_words,
                              logo_src=logo_src, newest=newest, image=None)))
    return {"index.html": home.encode(), "archive/index.html": archive.encode()}


def _md(text: str) -> str:
    return " ".join(text.replace("[", "(").replace("]", ")").split())


def llms_txt(company: str, reports: list[dict], origin: str) -> str:
    """The site for an AI assistant (llmstxt.org): every report with its plain-text copy, its figures
    and its PDF, and the newest report's own pages."""
    shown = [named(r, company) for r in reports]
    kind = kind_word(shown)
    lines = [f"# {company}", "",
             f"> {kind[:1].upper() + kind[1:]} from {company}. Each report page is a readable companion to the official PDF; "
             "every figure is copied unchanged from the PDF and each page links to it.", "", "## Reports", ""]
    for r in shown:
        at = f"{origin}{r['base']}"
        facts = [f"Added: {r['lastmod']}"] if r.get("lastmod") else []
        facts += [f"Markdown: {at}report.md", f"Figures: {at}figures.json", f"PDF: {at}source.pdf"]
        lines.append(f"- [{_md(r['name'])}]({at}): " + " · ".join(facts))
        if r is shown[0]:
            lines += [f"  - [{_md(c['title'])}]({c['path']})" for c in r.get("chapters") or []]
    lines += ["", "## Optional", "", f"- [Archive]({origin}/archive/)", f"- [Sitemap]({origin}/sitemap.xml)"]
    return "\n".join(lines) + "\n"
