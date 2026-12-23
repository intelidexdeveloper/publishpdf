import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, del, put, upload, useTenantRole } from "../api";
import { useMe } from "../App";
import DesignPicker, { type DesignDraft, type PdfReport, type ThemeT } from "../components/DesignPicker";
import DesignReview from "../components/DesignReview";
import DraftsWaiting from "../components/DraftsWaiting";
import { Button, Spinner } from "../components/Spinner";
import { formatSize } from "../components/UploadFlow";
import { reportName } from "../reportName";
import { STEP } from "../steps";
import { themeKey } from "../themeKey";
import { useReports, useTenantId } from "../workspace";

export default function Theme() {
  const tenantId = useTenantId();
  const me = useMe().data;
  const { canEdit: isAdmin } = useTenantRole(me, tenantId);  // admins and editors
  const qc = useQueryClient();
  const settings = useQuery({ queryKey: ["settings", tenantId], queryFn: () => api<{ theme: ThemeT }>(`/api/tenants/${tenantId}/settings`) });
  // The reports whose PDF "Match a report's PDF" can read, newest first.
  const reports = useReports(tenantId);
  const newest = (reports.data?.reports ?? [])
    .filter((r) => r.latest_version)
    .sort((a, b) => b.latest_version!.created_at.localeCompare(a.latest_version!.created_at));
  const pdfReports: PdfReport[] = newest.map((r) => ({ id: r.id, versionId: r.latest_version!.id, label: reportName(r) }));
  const published = newest.filter((r) => r.live_version_id);
  // The design in the picker, and the report its review opens on (null: not reviewing). The
  // picker keeps an unsaved design for this tab, so coming back from the review finds it again.
  const [draft, setDraft] = useState<DesignDraft | null>(null);
  const [reviewing, setReviewing] = useState<string | null>(null);
  const [justMade, setJustMade] = useState<string[]>([]);
  const review = (reportId: string) => { setMsg(null); setReviewing(reportId); window.scrollTo(0, 0); };
  const [msg, setMsg] = useState<string | null>(null);
  const save = useMutation({
    mutationFn: ({ theme, mode }: { theme: ThemeT; mode: string }) => put(`/api/tenants/${tenantId}/theme`, { mode, theme }),
    onSuccess: () => { setMsg("Saved. New reports use its logo, header, spacing and footer, in their own PDF's colours and fonts. To change pages that are already published, use Review on published reports."); qc.invalidateQueries({ queryKey: ["settings", tenantId] }); },
    onError: (e: Error) => setMsg(e.message),
  });
  if (settings.isError) return <p className="error">{settings.error.message}</p>;
  if (!settings.data || reports.isPending) return <><h1>Brand & design</h1><div className="sk sk-line" /><div className="sk sk-block" /></>;

  const saved = settings.data.theme;
  if (reviewing !== null && draft && published.length > 0) return (
    <DesignReview tenantId={tenantId!} theme={draft.theme} mode={draft.mode} dirty={themeKey(draft.theme) !== themeKey(saved)} saved={saved}
      reports={published} startWith={reviewing} onBack={() => setReviewing(null)}
      onApplied={({ drafts, unchanged }) => {
        const same = unchanged ? ` ${unchanged} ${unchanged === 1 ? "is" : "are"} already in this design.` : "";
        setJustMade(drafts);
        setMsg(drafts.length ? `The design is on ${drafts.length} draft${drafts.length === 1 ? "" : "s"}, listed below. Open each one to check and publish it.${same}`
          : "Nothing to change: the live pages are already in this design.");
        setReviewing(null);
        window.scrollTo(0, 0);
      }} />
  );

  return (
    <div className="stack">
      <div className="page-head" style={{ marginBottom: 0 }}>
        <div>
          <h1>Brand & design</h1>
          <p className="muted">Your logo, header and footer for every report page. A report's colours and fonts come from its own PDF, unless another design is picked when it is uploaded, later from its {STEP.review.title} step, or here with Review on published reports.</p>
        </div>
      </div>
      {msg && <p className="callout info" role="status">{msg}</p>}
      <DraftsWaiting reports={newest} first={justMade} />
      <Logo tenantId={tenantId!} has={!!settings.data.theme.logo} disabled={!isAdmin} onChange={() => qc.invalidateQueries({ queryKey: ["settings", tenantId] })} />
      {isAdmin ? (
        <DesignPicker tenantId={tenantId!} current={settings.data.theme} pdfReports={pdfReports} busy={save.isPending} applyLabel="Save as workspace design"
          onApply={(theme, { mode }) => save.mutate({ theme, mode })}
          onDraftChange={setDraft} onReview={published.length ? review : undefined} />
      ) : <p className="muted">Only admins can change the design.</p>}
    </div>
  );
}

/** The logo limit (backend/app/render/analyze.py LOGO_MAX_BYTES), in the decimal MB file browsers show. */
const LOGO_MAX_BYTES = 2_000_000;

/** The workspace logo: upload, replace or remove (also offered in a report's Design step). */
export function Logo({ tenantId, has, onChange, disabled }: { tenantId: string; has: boolean; onChange: () => void; disabled: boolean }) {
  const [err, setErr] = useState<string | null>(null);
  const [v, setV] = useState(0);
  const [busy, setBusy] = useState<null | "upload" | "remove">(null);
  const [picked, setPicked] = useState<{ name: string; size: number } | null>(null);
  return (
    <div className="card row" style={{ justifyContent: "space-between" }}>
      <div className="row">
        <strong>Logo</strong>
        {has && <img className="logo-thumb" src={`/api/tenants/${tenantId}/theme/logo?v=${v}`} alt="Current logo" />}
        <span className="muted small">{picked ? `${picked.name} · ${formatSize(picked.size)}. ` : ""}PNG, JPG or WebP, up to {formatSize(LOGO_MAX_BYTES)}.</span>
      </div>
      {!disabled && (
        <div className="btn-row">
          <label className={`button secondary ${busy === "upload" ? "is-busy" : ""}`} aria-busy={busy === "upload" || undefined}>
            <span className="btn-label">{has ? "Replace logo" : "Upload logo"}</span>
            {busy === "upload" && <Spinner label="Uploading the logo" />}
            <input type="file" hidden disabled={busy !== null} accept="image/png,image/jpeg,image/webp" onChange={async (e) => {
              const f = e.target.files?.[0]; if (!f) return;
              setPicked({ name: f.name, size: f.size });
              if (f.size > LOGO_MAX_BYTES) {   // say so before uploading, in the same MB the file browser shows
                setErr(`This logo is ${formatSize(f.size)}. The limit is ${formatSize(LOGO_MAX_BYTES)}: save it smaller and try again.`);
                e.target.value = ""; return;
              }
              const form = new FormData(); form.append("file", f);
              setBusy("upload");
              try { await upload(`/api/tenants/${tenantId}/theme/logo`, form); setErr(null); setV((x) => x + 1); onChange(); } catch (x) { setErr((x as Error).message); }
              finally { setBusy(null); e.target.value = ""; }
            }} />
          </label>
          {has && <Button className="link danger" busy={busy === "remove"} disabled={busy !== null} busyLabel="Removing the logo" onClick={async () => {
            setBusy("remove");
            try { await del(`/api/tenants/${tenantId}/theme/logo`); setErr(null); onChange(); } catch (x) { setErr((x as Error).message); }
            finally { setBusy(null); }
          }}>Remove</Button>}
        </div>
      )}
      {err && <p className="error">{err}</p>}
    </div>
  );
}
