import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api, formatDateTime, useTenantRole, type Report } from "../api";
import { useMe } from "../App";
import { Dropzone } from "../components/UploadFlow";
import { SkeletonCards } from "../components/Spinner";
import { reportPath } from "../paths";
import { isShown, searchReports, SHOWS, type Show } from "../reportList";
import { reportName, reportTitle } from "../reportName";
import { useReports, useTenantId, useWorkspaceSlug } from "../workspace";

const STATUS_CLASS: Record<string, string> = {
  Live: "ok", "Needs review": "info", "Validation issues": "bad", Processing: "warn", Failed: "bad", "Draft changes": "info",
};

const CARDS = 60;      // cards drawn at a time: a long list stays quick, "Show more" adds the next

function progress(r: Report): ("done" | "bad" | "")[] {
  const v = r.latest_version;
  const s = v?.status;
  return [
    "done",                                                             // uploaded
    s && s !== "processing" ? (s === "failed" ? "bad" : "done") : "",   // extracted & checked
    s === "needs_review" || s === "published" || r.live_version_id ? "done" : s === "validation_issues" ? "bad" : "",
    r.live_version_id ? "done" : "",                                    // live
  ];
}

export default function Home() {
  const tenantId = useTenantId();
  const me = useMe().data;
  const { canEdit: isAdmin } = useTenantRole(me, tenantId);  // admins and editors
  const ws = useWorkspaceSlug();
  const reports = useReports(tenantId);
  const domain = useQuery({
    queryKey: ["domain", tenantId],
    queryFn: () => api<{ domain: { hostname: string; status: string } | null; site_origin: string; custom_domain_live: boolean }>(`/api/tenants/${tenantId}/domain`),
  });
  const list = reports.data?.reports ?? [];
  // What the list shows is in the address (?show=drafts&q=itc), so it can be linked to, and going
  // back from a report returns to the same list.
  const [params, setParams] = useSearchParams();
  const show = SHOWS.find((x) => x.key === params.get("show"))?.key ?? "all";
  const typed = params.get("q") ?? "";
  const [cards, setCards] = useState(CARDS);
  const narrow = (next: { show?: Show; q?: string }) => {
    const n = new URLSearchParams(params);
    const to = { show, q: typed, ...next };
    if (to.show === "all") n.delete("show"); else n.set("show", to.show);
    if (to.q) n.set("q", to.q); else n.delete("q");
    setParams(n, { replace: true });
    setCards(CARDS);
  };
  const named = searchReports(list, typed, (r) => `${reportName(r)} ${r.status}`);
  const found = named.filter((r) => isShown(r, show));

  return (
    <div className="stack" style={{ gap: 24 }}>
      <div className="page-head" style={{ marginBottom: 0 }}>
        <div>
          <h1>Welcome</h1>
          <p className="muted home-lead">Upload a PDF, pick a look, review what we built, then publish it and share the link.</p>
        </div>
        {domain.data && (
          <a className="button secondary" href={domain.data.site_origin} target="_blank" rel="noreferrer">
            View your site ↗
          </a>
        )}
      </div>

      {isAdmin ? <Dropzone tenantId={tenantId!} compact={list.length > 0} /> : (
        <div className="callout info">You're a reviewer in this workspace: you can review PDFs, comment and flag issues. Ask an admin to upload new PDFs.</div>
      )}

      {reports.isPending && <SkeletonCards count={3} label="Loading your PDFs" />}
      {reports.isError && <p className="error">{reports.error.message}</p>}
      {list.length > 0 && (
        <section>
          <div className="toolbar" style={{ marginBottom: 12 }}>
            <h2 style={{ margin: 0 }}>Your PDFs</h2>
            <span className="muted small">{list.length}</span>
            <input className="pdf-search" type="search" value={typed} onChange={(e) => narrow({ q: e.target.value })} placeholder="Search by company, period or type" aria-label="Search your PDFs" />
            <div className="seg" role="group" aria-label="Which PDFs to show">
              {SHOWS.map((x) => <button key={x.key} type="button" className={show === x.key ? "active" : ""} aria-pressed={show === x.key}
                onClick={() => narrow({ show: x.key })}>{x.label} ({named.filter((r) => isShown(r, x.key)).length})</button>)}
            </div>
          </div>
          {!found.length && (
            <p className="muted" role="status">{typed ? `No ${show === "drafts" ? "draft" : show === "live" ? "live PDF" : "PDF"} matches “${typed}”.` : show === "drafts" ? "No drafts: everything is published." : "Nothing is published yet."}{" "}
              <button type="button" className="link" onClick={() => narrow({ show: "all", q: "" })}>Show all PDFs</button></p>
          )}
          <div className="report-grid">
            {found.slice(0, cards).map((r) => {
              const v = r.latest_version;
              const steps = progress(r);
              return (
                <Link key={r.id} className="report-card" to={reportPath(ws, r)}>
                  <div className="rc-top">
                    <div className="rc-thumb">{v && v.schema_sha256 && <img loading="lazy" decoding="async" alt="" src={`/api/tenants/${tenantId}/reports/${r.id}/versions/${v.id}/thumb.webp`}
                      onError={(e) => { e.currentTarget.style.display = "none"; }} />}</div>
                    <div style={{ minWidth: 0 }}>
                      <div className="rc-title">{reportTitle(r)}</div>
                      <div className="muted small" style={{ whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>{r.report_type === "general" ? "Document" : r.company_name}</div>
                      <div style={{ marginTop: 6 }}><span className={`badge ${STATUS_CLASS[r.status] ?? ""}`}>{r.status}</span></div>
                    </div>
                  </div>
                  <div className="rc-steps" aria-label="Progress: uploaded, checked, ready to publish, live">
                    {steps.map((s, i) => <span key={i} className={s} />)}
                  </div>
                  <div className="rc-foot">
                    <span>
                      {r.status === "Processing" && v?.stage ? v.stage.replace(/^(\w+):\s*/, "") :
                        v?.validation && !v.validation.figures_checked ? "Nothing to check" :
                        v?.validation ? `${v.validation.passed.toLocaleString()} of ${v.validation.figures_checked.toLocaleString()} figures verified` : "–"}
                    </span>
                    <span>{formatDateTime(r.updated_at).split(",")[0]}</span>
                  </div>
                </Link>
              );
            })}
          </div>
          {found.length > cards && <button type="button" className="secondary" style={{ marginTop: 14 }} onClick={() => setCards(cards + CARDS)}>Show more ({found.length - cards})</button>}
        </section>
      )}
    </div>
  );
}
