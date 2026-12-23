import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { post, put, type Report } from "../api";
import { inParts, searchReports } from "../reportList";
import { reportName } from "../reportName";
import { LivePreview, type ThemeT } from "./DesignPicker";
import { Button } from "./Spinner";

const ROWS = 50;          // a longer list is narrowed with the search box
const PART = 10;          // reports per request, so a long list never runs into a time limit

/** What the report's page looks like now: the workspace design with the report's own on top. */
function designNow(saved: ThemeT, report: Report): ThemeT {
  const own = (report.theme_override ?? {}) as Partial<ThemeT>;
  return { ...saved, ...own, colors: { ...saved.colors, ...own.colors }, typography: { ...saved.typography, ...own.typography }, logo: saved.logo };
}

/** Brand & design's review: the design on the real published reports, next to how each looks now,
 *  before anything is changed. Applying saves the design and puts it on the ticked reports, in a
 *  draft each; the live pages change when those are published. */
export default function DesignReview({ tenantId, theme, mode, dirty, saved, reports, startWith, onBack, onApplied }: {
  tenantId: string;
  theme: ThemeT;
  mode: string;
  /** The design isn't the saved workspace design yet: applying saves it first. */
  dirty: boolean;
  saved: ThemeT;
  /** The published reports, newest first. */
  reports: Report[];
  startWith?: string;
  onBack: () => void;
  onApplied: (result: { drafts: string[]; unchanged: number }) => void;
}) {
  const qc = useQueryClient();
  const [openId, setOpenId] = useState(() => (reports.find((r) => r.id === startWith) ?? reports[0]).id);
  const [ticked, setTicked] = useState<ReadonlySet<string>>(() => new Set([openId]));
  const [typed, setTyped] = useState("");
  const [look, setLook] = useState<"new" | "now">("new");
  const [done, setDone] = useState(0);
  const open = reports.find((r) => r.id === openId) ?? reports[0];
  const found = useMemo(() => searchReports(reports, typed, reportName), [reports, typed]);
  const chosen = reports.filter((r) => ticked.has(r.id));
  const allFound = found.length > 0 && found.every((r) => ticked.has(r.id));
  const now = useMemo(() => designNow(saved, open), [saved, open]);
  const tick = (ids: string[], on: boolean) => setTicked((t) => {
    const n = new Set(t);
    for (const id of ids) if (on) n.add(id); else n.delete(id);
    return n;
  });

  const refresh = () => Promise.all(["settings", "reports", "report", "version"].map((k) => qc.invalidateQueries({ queryKey: [k] })));
  const apply = useMutation({
    mutationFn: async () => {
      setDone(0);
      if (dirty) await put(`/api/tenants/${tenantId}/theme`, { mode, theme });
      const drafts: string[] = [];
      let unchanged = 0;
      for (const part of inParts(chosen.map((r) => r.id), PART)) {
        const r = await post<{ drafts: { report_id: string }[]; unchanged: string[] }>(`/api/tenants/${tenantId}/theme/apply-to-live`, { report_ids: part });
        drafts.push(...r.drafts.map((d) => d.report_id));
        unchanged += r.unchanged.length;
        setDone((n) => n + part.length);
      }
      return { drafts, unchanged };
    },
    // The saved design and the list are fetched again before going back, so the page opens on them
    // (also after a failure part way: what was applied until then is applied).
    onSuccess: async (result) => { await refresh(); onApplied(result); },
    onError: () => refresh(),
  });
  const n = chosen.length;

  return (
    <div className="stack">
      <div className="page-head" style={{ marginBottom: 0 }}>
        <div>
          <h1>Review the design on your reports</h1>
          <p className="muted">Click a report to see it in the new design. Tick the ones to change.</p>
        </div>
        <button type="button" className="secondary" disabled={apply.isPending} onClick={onBack}>← Back to Brand & design</button>
      </div>
      <div className="design-flow">
        <div className="design-steps">
          <section className="card review-pick" aria-label="Published reports">
            {reports.length > 5 && <input type="search" value={typed} onChange={(e) => setTyped(e.target.value)} placeholder="Search published reports" aria-label="Search published reports" />}
            <label className="check review-all">
              <input type="checkbox" checked={allFound} disabled={!found.length || apply.isPending} onChange={(e) => tick(found.map((r) => r.id), e.target.checked)} />
              {typed.trim() ? `Select all ${found.length} found` : `Select all ${reports.length}`}
            </label>
            <ul className="review-reports">
              {found.slice(0, ROWS).map((r) => (
                <li key={r.id} className={r.id === open.id ? "open" : ""}>
                  <input type="checkbox" checked={ticked.has(r.id)} disabled={apply.isPending} onChange={(e) => tick([r.id], e.target.checked)} aria-label={`Change ${reportName(r)}`} />
                  <button type="button" onClick={() => setOpenId(r.id)} aria-current={r.id === open.id || undefined}>{reportName(r)}</button>
                </li>
              ))}
            </ul>
            {found.length > ROWS && <p className="hint">Showing {ROWS} of {found.length}. Search to find the others.</p>}
            {!found.length && <p className="hint">No published report matches “{typed.trim()}”.</p>}
          </section>
          <div className="design-save">
            {apply.isError && <p className="error" role="alert" style={{ margin: 0 }}>{done > 0 ? `Applied to ${done} of ${n}, then stopped: ` : ""}{apply.error.message}</p>}
            <Button className="primary lg" busy={apply.isPending} busyLabel={`Applying the design: ${done} of ${n} done`} disabled={!n} onClick={() => apply.mutate()}>
              {n ? `Apply to ${n} report${n === 1 ? "" : "s"}` : "Tick a report to apply"}
            </Button>
            <p className="hint" style={{ margin: 0 }}>This {dirty ? "saves the design for your workspace and " : ""}makes a draft of each report. Live pages don't change until you publish the drafts.</p>
          </div>
        </div>
        <section className="design-part design-preview" aria-label="Preview">
          <div className="toolbar" style={{ justifyContent: "space-between", marginBottom: 8 }}>
            <strong className="draft-name">{reportName(open)}</strong>
            <div className="seg" role="group" aria-label="Which design to show">
              <button type="button" className={look === "new" ? "active" : ""} aria-pressed={look === "new"} onClick={() => setLook("new")}>New design</button>
              <button type="button" className={look === "now" ? "active" : ""} aria-pressed={look === "now"} onClick={() => setLook("now")}>Current design</button>
            </div>
          </div>
          <LivePreview key={open.id} tenantId={tenantId} reportId={open.id} theme={look === "new" ? theme : now}
            caption={look === "new" ? "How the report will look. Nothing has changed yet." : "How the report looks now."} />
        </section>
      </div>
    </div>
  );
}
