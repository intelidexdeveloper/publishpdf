import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { creditsN, pagesN } from "../allowance";
import { api } from "../api";
import { ReportLink } from "../workspace";
import { Section, shortDate } from "./BillingUi";
import { IconDocument, IconSparkle } from "./Icons";
import { SkeletonRows } from "./Spinner";

/** GET /usage/by-pdf (backend/app/usage_by_pdf.py). */
interface PdfUse {
  report_id: string | null;
  /** null: AI work that isn't about one PDF. */
  report: string | null;
  deleted: boolean;
  /** The pages the PDF has. */
  pdf_pages: number | null;
  at: string;
  pages: number;
  from_added: number;
  uploads: number;
  credits: number;
  features: { label: string; credits: number }[];
}
interface PdfUses {
  month: string | null; trial: boolean; months: string[]; items: PdfUse[]; totals: { pages: number; credits: number };
}

const SHOWN = 20;
const monthName = (m: string) => new Date(`${m}-01T00:00:00Z`).toLocaleDateString("en-GB", { month: "long", year: "numeric", timeZone: "UTC" });

/** What each PDF used of both allowances, and what its credits went on. It opens on the time the
 *  meters above count, so its total is what they show as used. */
export default function UsedByPdf({ tenantId }: { tenantId: string }) {
  const [month, setMonth] = useState("");            // "": what the meters count now
  const [all, setAll] = useState(false);
  // (under "page-history", so an upload or a top-up refreshes it)
  const uses = useQuery({ queryKey: ["page-history", tenantId, month],
    queryFn: () => api<PdfUses>(`/api/tenants/${tenantId}/usage/by-pdf${month ? `?month=${month}` : ""}`) });
  // The months to choose from, kept while another month loads.
  const [known, setKnown] = useState<string[]>([]);
  const months = uses.data?.months ?? known;
  const now = new Date().toISOString().slice(0, 7);
  const earlier = months.filter((m) => m !== now);
  const d = uses.data;
  const shown = d ? (all ? d.items : d.items.slice(0, SHOWN)) : [];
  return (
    <Section title="Used by each PDF" icon={<IconDocument size={17} />} sub="The pages and AI credits each PDF used, newest first"
      action={earlier.length > 0 && (
        <select value={month} aria-label="Month" onChange={(e) => { setKnown(months); setAll(false); setMonth(e.target.value); }}>
          <option value="">{(month === "" && d?.trial) ? "Free trial" : "This month"}</option>
          {earlier.map((m) => <option key={m} value={m}>{monthName(m)}</option>)}
        </select>
      )}>
      {uses.isError ? <p className="error small">{uses.error.message}</p> : !d ? <SkeletonRows rows={3} label="Loading what each PDF used" />
        : d.items.length === 0 ? (
          <div className="bp-empty">
            <span className="bp-empty-icon" aria-hidden><IconDocument size={22} /></span>
            <strong>Nothing used yet</strong>
            <span className="muted small">When you upload a PDF, it shows up here with the pages and AI credits it used.</span>
          </div>
        ) : (
          <>
            <ul className="bp-list bp-uses bp-pdf-uses">
              {shown.map((h, i) => (
                <li key={h.report_id ?? i} className="bp-row">
                  <span className="bp-row-icon" aria-hidden>{h.report ? <IconDocument size={16} /> : <IconSparkle size={16} />}</span>
                  <div className="bp-row-main">
                    <div className="bp-row-label">{h.report && h.report_id ? <ReportLink tenantId={tenantId} reportId={h.report_id}>{h.report}</ReportLink>
                      : h.report ?? "AI work not tied to one PDF"}</div>
                    <div className="bp-row-detail muted">
                      {[h.pdf_pages && `${h.pdf_pages.toLocaleString()}-page PDF`, shortDate(h.at), h.uploads > 1 && `${h.uploads} uploads`, h.deleted && "deleted"].filter(Boolean).join(" · ")}
                    </div>
                    {h.features.length > 0 && (
                      <div className="bp-row-detail muted">
                        {h.features.map((f, j) => <span key={f.label}>{j > 0 && " · "}{f.label} <span className="bp-num">{f.credits.toLocaleString()}</span></span>)}
                      </div>
                    )}
                  </div>
                  {h.report && (
                    <div className="bp-row-action bp-use-n">
                      <span className="bp-num">{pagesN(h.pages)}</span>
                      {h.from_added > 0 && <span className="muted small">{h.from_added.toLocaleString()} from top-ups</span>}
                    </div>
                  )}
                  <div className="bp-row-action bp-use-n"><span className="bp-num">{creditsN(h.credits)}</span></div>
                </li>
              ))}
            </ul>
            {!all && d.items.length > SHOWN && <button type="button" className="link" onClick={() => setAll(true)}>Show all {d.items.length.toLocaleString()}</button>}
            <p className="bp-pdf-total"><strong>Total</strong> <span className="bp-num">{pagesN(d.totals.pages)}</span> <span className="bp-num">{creditsN(d.totals.credits)}</span></p>
            <p className="muted small" style={{ margin: "4px 0 0" }}>A PDF's pages count once. Building it again can still use AI credits. The credit total is rounded up.</p>
          </>
        )}
    </Section>
  );
}
