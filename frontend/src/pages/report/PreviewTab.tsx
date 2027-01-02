import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { api, formatDateTime, post, toDecide, useTenantRole, type Report, type SchemaDoc, type VersionDetail } from "../../api";
import { useMe } from "../../App";
import RebuildCard from "../../components/RebuildCard";
import { Button } from "../../components/Spinner";
import ApprovalSummary from "./ApprovalSummary";
import FigureEditor from "./FigureEditor";
import { stepLabel } from "../../steps";

const DESKTOP_W = 1280;   // width the desktop preview is laid out at

interface CommentRow { id: string; section_id: string; body: string; by: string; at: string; resolved: boolean }

/** The page's title, and changing it before publishing (the page is built again with it). A title
 * the AI wrote, for a document that prints none, says so. */
function TitleCard({ base, version }: { base: string; version: VersionDetail }) {
  const qc = useQueryClient();
  const dt = version.doc_title;
  const [editing, setEditing] = useState(false);
  const [value, setValue] = useState(dt?.title ?? "");
  const save = useMutation({
    mutationFn: (title: string) => api(`${base}/title`, { method: "PUT", body: JSON.stringify({ title }) }),
    onSuccess: () => { setEditing(false); void qc.invalidateQueries({ queryKey: ["version", version.id] }); },
  });
  if (!dt?.editable) return null;
  const submit = (e: FormEvent) => { e.preventDefault(); if (value.trim()) save.mutate(value.trim()); };
  return (
    <section className="card title-card" aria-label="Page title">
      {editing ? (
        <form className="toolbar" onSubmit={submit} style={{ gap: 10 }}>
          <label className="field" style={{ flex: 1, margin: 0 }}><span className="label">Page title</span>
            <input value={value} maxLength={120} autoFocus onChange={(e) => setValue(e.target.value)} /></label>
          <Button type="submit" className="primary" busy={save.isPending} busyLabel="Saving" disabled={!value.trim()}>Save and rebuild</Button>
          <button type="button" className="link" onClick={() => { setEditing(false); setValue(dt.title ?? ""); }}>Cancel</button>
        </form>
      ) : (
        <div className="toolbar" style={{ justifyContent: "space-between", gap: 10 }}>
          <div>
            <span className="muted small">Page title</span>
            <div><strong>{dt.title ?? "No title: the page shows the company's name"}</strong>
              {dt.source === "ai" && <span className="muted small"> · written by AI, as the PDF prints no title</span>}</div>
          </div>
          <button type="button" className="secondary" onClick={() => { setValue(dt.title ?? ""); setEditing(true); }}>Change</button>
        </div>
      )}
      {save.isError && <p className="error small" role="alert">{(save.error as Error).message}</p>}
    </section>
  );
}

export default function PreviewTab({ tenantId, report, version, hidePublish = false }: { tenantId: string; report: Report; version: VersionDetail; hidePublish?: boolean }) {
  const me = useMe().data;
  const { canEdit: isAdmin } = useTenantRole(me, tenantId);  // admins and editors
  const qc = useQueryClient();
  const base = `/api/tenants/${tenantId}/reports/${report.id}/versions/${version.id}`;
  const [width, setWidth] = useState<"desktop" | "mobile">("desktop");
  const [sideBySide, setSideBySide] = useState(true);
  const [section, setSection] = useState<string | null>(version.sections[0]?.id ?? null);
  const iframe = useRef<HTMLIFrameElement>(null);
  const pdfPane = useRef<HTMLDivElement>(null);
  // The desktop preview renders at a real desktop width and is scaled to fit: squeezed
  // beside the PDF at its natural size it would fall into the phone layout.
  const stage = useRef<HTMLDivElement>(null);
  const [stageW, setStageW] = useState(0);
  useEffect(() => {
    const el = stage.current;
    if (!el) return;
    const ro = new ResizeObserver(([e]) => setStageW(e.contentRect.width));
    ro.observe(el);
    return () => ro.disconnect();
  }, [version.bundle_sha256, width]);
  const followPdf = useRef(true);
  // A figure clicked on the page opens here to be corrected.
  const editable = isAdmin && version.published_at === null;
  const [figId, setFigId] = useState<string | null>(null);
  useEffect(() => { setFigId(null); }, [version.id]);
  const schema = useQuery({
    queryKey: ["schema", version.id, version.schema_sha256], queryFn: () => api<SchemaDoc>(`${base}/schema`),
    enabled: editable && !!figId && !!version.schema_sha256,
    placeholderData: (prev, q) => (q?.queryKey[1] === version.id ? prev : undefined),
  });
  const figure = figId ? schema.data?.figures[figId] : undefined;
  // Where the reader was on the page (which of its pages, how far down), so the page updated with
  // a correction opens at the same spot instead of back at the top.
  const spot = useRef<{ path: string; y: number } | null>(null);
  const loaded = useRef<string | null>(null);
  const frameAt = () => {
    try {
      const w = iframe.current?.contentWindow;
      return w && w.location.pathname.startsWith(`${base}/preview`) ? { path: w.location.pathname, y: w.scrollY } : null;
    } catch { return null; }                 // (a page of another site: nothing to come back to)
  };
  // Worked out once per built page: a new address on the same frame would load it again. (A page
  // rebuilt after a correction opens on the page the figure was clicked on.)
  const frameSrc = useMemo(() => (spot.current?.path.startsWith(`${base}/preview`) ? spot.current.path : `${base}/preview`),
    [base, version.bundle_sha256, width]); // eslint-disable-line react-hooks/exhaustive-deps
  const onFrameLoad = () => {
    const was = spot.current;
    if (loaded.current && loaded.current !== version.bundle_sha256 && was && frameAt()?.path === was.path)
      iframe.current?.contentWindow?.scrollTo({ top: was.y, behavior: "instant" });
    loaded.current = version.bundle_sha256;
  };
  // Keeping the PDF and the web page together (PREVIEW_SYNC in backend/app/api/report_routes.py): a
  // place on either side is a PDF page and how far down it (14.25). The side last touched leads.
  const lead = useRef<"web" | "pdf">("web");
  const place = useRef(1);
  const opening = useRef<number | undefined>(undefined);
  useEffect(() => () => clearTimeout(opening.current), []);
  const shownAt = useQuery({ queryKey: ["preview-pages", version.id, version.bundle_sha256], enabled: sideBySide && !!version.bundle_sha256,
    queryFn: () => api<{ home: string | null; pages: Record<string, string> }>(`${base}/preview-pages`), staleTime: Infinity });
  const pdfImg = (n: number) => pdfPane.current?.querySelector<HTMLElement>(`[data-page="${n}"]`) ?? null;
  const showPdfAt = (at: number) => {
    const pane = pdfPane.current, el = pdfImg(Math.floor(at));
    // (only the pane: scrollIntoView would also scroll the whole window)
    if (pane && el) pane.scrollTo({ top: el.offsetTop - 8 + (at % 1) * el.offsetHeight, behavior: "instant" });
  };
  const pdfAt = (): number | null => {
    const pane = pdfPane.current;
    if (!pane) return null;
    const last = version.pages[version.pages.length - 1]?.page;
    if (last && pane.scrollTop > 2 && pane.scrollTop >= pane.scrollHeight - pane.clientHeight - 2) return last + 0.999;
    let at: number | null = null;
    for (const p of version.pages) {
      const el = pdfImg(p.page);
      if (!el || (at !== null && el.offsetTop - 8 > pane.scrollTop)) break;
      at = p.page + Math.max(0, Math.min(0.999, (pane.scrollTop - el.offsetTop + 8) / (el.offsetHeight || 1)));
    }
    return at;
  };
  const tidy = (f: string) => f.replace(/\/?(index\.html)?$/, "");
  const showWebAt = (at: number) => {
    const w = iframe.current?.contentWindow;
    const file = shownAt.data?.pages[String(Math.floor(at))];
    clearTimeout(opening.current);
    if (!w) return;
    const now = frameAt()?.path.slice(`${base}/preview/`.length) || shownAt.data?.home || "";
    if (!file || tidy(file) === tidy(now)) w.postMessage({ ppdf: "goto", page: at }, location.origin);
    // That PDF page is on another web page (a chapter): opened once the PDF stays there a moment.
    // When it has loaded it says so, and is sent to the place (onMsg, "load").
    else opening.current = window.setTimeout(() => w.location.replace(`${base}/preview/${file}`), 200);
  };
  const leadPdf = () => { lead.current = "pdf"; };
  const onPdfScroll = () => {
    if (lead.current !== "pdf") return;
    const at = pdfAt();
    if (at === null) return;
    place.current = at;
    onPage(Math.floor(at));
    if (followPdf.current) showWebAt(at);
  };

  useEffect(() => {
    function onMsg(ev: MessageEvent) {
      if (ev.source !== iframe.current?.contentWindow || !ev.data?.ppdf) return;
      if (ev.data.ppdf === "figure") {
        spot.current = frameAt();
        if (editable) setFigId(String(ev.data.id));
        return;
      }
      if (ev.data.ppdf === "lead") { lead.current = "web"; clearTimeout(opening.current); return; }
      if (ev.data.ppdf !== "at") return;
      const { page, section: id, load } = ev.data as { page: number | null; section: string | null; load: boolean };
      if (load && lead.current === "pdf" && followPdf.current) { showWebAt(place.current); return; }
      const sec = version.sections.find((s) => s.id === id);
      const at = page ?? sec?.page ?? null;            // (a page built without page marks: its sections)
      if (sec) setSection(sec.id);
      else if (at !== null) onPage(Math.floor(at));
      if (at === null) return;
      place.current = at;
      if (followPdf.current) showPdfAt(at);
    }
    addEventListener("message", onMsg);
    return () => removeEventListener("message", onMsg);
  }, [version.sections, editable, shownAt.data]); // eslint-disable-line react-hooks/exhaustive-deps

  // Comments stay keyed by section: a page's comments go to the last section starting on or before it.
  const onPage = (n: number) => {
    const sec = [...version.sections].reverse().find((x) => (x.page ?? 0) <= n) ?? version.sections[0];
    if (sec) setSection(sec.id);
  };
  const comments = useQuery({ queryKey: ["comments", version.id], queryFn: () => api<{ comments: CommentRow[] }>(`${base}/comments`) });
  const settings = useQuery({ queryKey: ["settings", tenantId], queryFn: () => api<{ site_origin: string }>(`/api/tenants/${tenantId}/settings`) });

  if (!version.bundle_sha256) return <p className="muted">The web page will appear here once it has been generated.</p>;
  const previewUrl = `${base}/preview`;      // no trailing slash: the hosted /api forwarding drops those

  return (
    <div className="stack">
      <RebuildCard base={base} version={version} canChange={isAdmin && version.published_at === null} />
      {isAdmin && <TitleCard base={base} version={version} />}
      <div className="toolbar">
        <div className="seg" role="group" aria-label="Width">
          <button className={width === "desktop" ? "active" : ""} onClick={() => setWidth("desktop")}>Desktop</button>
          <button className={width === "mobile" ? "active" : ""} onClick={() => setWidth("mobile")}>Mobile</button>
        </div>
        <label className="check"><input type="checkbox" checked={sideBySide} onChange={(e) => setSideBySide(e.target.checked)} /> Side by side with the PDF</label>
        {sideBySide && <label className="check"><input type="checkbox" defaultChecked onChange={(e) => {
          followPdf.current = e.target.checked;
          if (!e.target.checked) return;                 // (turned on: the other side comes to where the reader is)
          if (lead.current === "pdf") onPdfScroll(); else showPdfAt(place.current);
        }} /> Sync scrolling</label>}
        <a href={previewUrl} target="_blank" rel="noreferrer">Open preview in a new tab</a>
        <span className="muted small">This is exactly the page that will publish (the preview adds only scroll syncing and clickable figures).</span>
      </div>
      {editable && !figId && !!version.headline?.figures && <p className="muted small" style={{ margin: 0 }}><strong>To correct a number, click it on the web page.</strong></p>}
      {editable && figId && (
        <section className="card figure-panel" aria-label="Correct this figure">
          <div className="toolbar" style={{ justifyContent: "space-between" }}>
            <h2 style={{ margin: 0 }}>Correct this figure{figure ? <span className="muted small"> · page {figure.source.page}{figure.row_label ? ` · ${figure.row_label}` : ""}{figure.col_label ? ` · ${figure.col_label}` : ""}</span> : null}</h2>
            <button type="button" className="link" onClick={() => setFigId(null)}>Close</button>
          </div>
          {figure ? <FigureEditor key={figure.id} tenantId={tenantId} report={report} version={version} figure={figure} />
            : schema.isError ? <p className="error small" role="alert">{schema.error.message}</p>
            : schema.isPending ? <p className="muted small">Loading this figure…</p>
            : <p className="muted small">This figure can't be edited here. Find it in Extracted data.</p>}
        </section>
      )}

      <div className="preview-layout">
        <div className={`preview-panes ${sideBySide ? "two" : ""}`}>
          {sideBySide && (
            <div className="pdf-pane" ref={pdfPane} role="region" aria-label="Original PDF" tabIndex={0} onScroll={onPdfScroll}
                 onWheel={leadPdf} onTouchStart={leadPdf} onPointerDown={leadPdf} onKeyDown={leadPdf}>
              {version.pages.map((p) => (
                <img key={p.page} data-page={p.page} loading="lazy" src={`${base}/pages/${p.page}.png?zoom=1.25`} alt={`PDF page ${p.page}`}
                     width={Math.round(p.width * 1.25)} style={{ aspectRatio: `${p.width} / ${p.height}` }} />
              ))}
            </div>
          )}
          <div className="frame-wrap">
            {width === "mobile" ? (
              <iframe key={version.bundle_sha256} ref={iframe} title="Page preview" src={frameSrc} onLoad={onFrameLoad} style={{ width: 390 }} />
            ) : (
              <div className="frame-stage" ref={stage}>
                {(() => {
                  const scale = stageW && stageW < DESKTOP_W ? stageW / DESKTOP_W : 1;
                  // (keyed by the built page: a page rebuilt in place, e.g. in a new design, loads again)
                  return <iframe key={version.bundle_sha256} ref={iframe} title="Page preview" src={frameSrc} onLoad={onFrameLoad}
                                 style={scale < 1 ? { width: DESKTOP_W, height: `calc(76vh / ${scale})`, transform: `scale(${scale})` } : { width: "100%" }} />;
                })()}
              </div>
            )}
          </div>
        </div>
      </div>

      {section && (
        <div className="card">
          <Comments base={base} sectionId={section} rows={comments.data?.comments ?? []} readonly={version.published_at !== null} onChange={() => qc.invalidateQueries({ queryKey: ["comments", version.id] })} />
        </div>
      )}

      {!hidePublish && <PublishPanel tenantId={tenantId} report={report} version={version} isAdmin={isAdmin} siteOrigin={settings.data?.site_origin} />}
    </div>
  );
}

function Comments({ base, sectionId, rows, readonly, onChange }: { base: string; sectionId: string; rows: CommentRow[]; readonly: boolean; onChange: () => void }) {
  const [body, setBody] = useState("");
  const add = useMutation({ mutationFn: () => post(`${base}/comments`, { section_id: sectionId, body }), onSuccess: () => { setBody(""); onChange(); } });
  const resolve = useMutation({ mutationFn: (id: string) => post(`${base}/comments/${id}/resolve`), onSuccess: onChange });
  const mine = rows.filter((c) => c.section_id === sectionId);
  function submit(e: FormEvent) { e.preventDefault(); if (body.trim()) add.mutate(); }
  return (
    <div className="comments">
      <h3>Comments on this section</h3>
      {mine.length === 0 && <p className="muted small">No comments yet.</p>}
      <ul>
        {mine.map((c) => (
          <li key={c.id} className={c.resolved ? "muted" : ""}>
            <div className="small"><strong>{c.by}</strong> · {formatDateTime(c.at)}</div>
            <div>{c.body}</div>
            {!c.resolved && !readonly && <Button className="link small" busy={resolve.isPending && resolve.variables === c.id} disabled={resolve.isPending} busyLabel="Resolving" onClick={() => resolve.mutate(c.id)}>Resolve</Button>}
          </li>
        ))}
      </ul>
      {!readonly && (
        <form onSubmit={submit}>
          <textarea aria-label="Add a comment" rows={3} value={body} onChange={(e) => setBody(e.target.value)} placeholder="Add a comment…" />
          <Button className="secondary" disabled={!body.trim()} busy={add.isPending} busyLabel="Posting the comment">Comment</Button>
        </form>
      )}
    </div>
  );
}

export function PublishPanel({ tenantId, report, version, isAdmin, siteOrigin, onGo }: {
  tenantId: string; report: Report; version: VersionDetail; isAdmin: boolean; siteOrigin?: string;
  /** Opens another step (the wizard's links back to Review page and Design), on one of its tabs. */
  onGo?: (step: "review" | "design", tab?: string) => void;
}) {
  const qc = useQueryClient();
  const [confirmed, setConfirmed] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const publish = useMutation({
    mutationFn: () => post(`/api/tenants/${tenantId}/reports/${report.id}/versions/${version.id}/publish`, { confirm_reviewed: confirmed }),
    onSuccess: () => { ["report", "version", "reports"].forEach((k) => qc.invalidateQueries({ queryKey: [k] })); },
    onError: (e: Error) => setErr(e.message),
  });
  if (version.is_live) {
    const liveUrl = siteOrigin && `${siteOrigin}${report.public_path ?? report.path}`;
    return (
      <div className="callout ok">
        <strong>This version is live.</strong> Published {formatDateTime(version.published_at)}.{" "}
        {liveUrl && <a href={liveUrl} target="_blank" rel="noreferrer">View the live page</a>}
        {liveUrl && version.has_overview && <>{" · "}<a href={`${liveUrl}overview/`} target="_blank" rel="noreferrer">View the overview page</a></>}
      </div>
    );
  }
  if (version.published_at) return <p className="callout info">This version was published earlier and has been replaced. You can roll back to it from Version history.</p>;
  const blocking = toDecide(version);
  const reasons: string[] = [];
  if (version.status === "processing") reasons.push("Checks are still running.");
  // Step 1 is where the stepper marks them ("! N to resolve") and lists them for a decision.
  if (blocking > 0) reasons.push(`${blocking} blocking issue${blocking === 1 ? " is" : "s are"} open. Resolve ${blocking === 1 ? "it" : "them"} in ${stepLabel("verify")}.`);
  if (!version.validated_current && version.status !== "processing") reasons.push("The latest changes haven't been checked yet.");
  if (version.disclaimer_problem) reasons.push(version.disclaimer_problem);
  const ready = reasons.length === 0;
  // a new design of the live page: its figures were approved when that was published
  const same = !!version.same_figures_as_live;
  // Why the button can't be used yet, said next to it.
  const summary = <ApprovalSummary tenantId={tenantId} report={report} version={version} onGo={onGo}
    previewUrl={`/api/tenants/${tenantId}/reports/${report.id}/versions/${version.id}/preview`} />;
  const why = !ready ? (reasons.length === 1 ? reasons[0] : "Sort the items listed above first.") : !confirmed && !same ? "Tick the box above first." : null;
  return (
    <div className="card publish" id="publish-panel" style={{ scrollMarginTop: 16 }}>
      <h2>Approve and publish</h2>
      {!isAdmin ? (
        <>{summary}<p className="muted">Only a workspace admin can publish. You can leave comments and flag issues.</p></>
      ) : (
        <>
          {!ready && <ul className="reasons">{reasons.map((r) => <li key={r}>{r}</li>)}</ul>}
          {summary}
          {same ? <p className="callout ok small">Only the design changed. The figures, text and tables are the same as on your live page, which were approved when it was published.</p> : <label className="check">
            <input type="checkbox" checked={confirmed} disabled={!ready} onChange={(e) => setConfirmed(e.target.checked)} />
            {report.report_type === "general" || !version.headline?.figures
              ? "I have checked this page against the PDF."
              : "I have reviewed the figures on this page against the PDF."}
          </label>}
          {err && <p className="error" role="alert">{err}</p>}
          <div className="btn-row">
            <Button className="primary" disabled={!ready || (!confirmed && !same)} busy={publish.isPending} busyLabel="Publishing" aria-describedby={why ? "publish-why" : undefined} onClick={() => publish.mutate()}>
              Approve and publish
            </Button>
            {why && <span id="publish-why" className={`small ${ready ? "muted" : "error"}`}>{why}</span>}
          </div>
          {onGo && (
            <p className="small btn-row">
              <button type="button" className="link" onClick={() => onGo("design")}>Change the design</button>
            </p>
          )}
          <p className="muted small">Publishing creates a permanent, unchangeable version. Later changes become a new draft; you can roll back at any time.</p>
        </>
      )}
    </div>
  );
}
