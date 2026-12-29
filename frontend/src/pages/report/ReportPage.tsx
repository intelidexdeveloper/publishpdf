import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { Link, useLocation, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { api, ApiError, del, DESIGN_SOURCE_LABEL, designSourceOf, post, put, REPORT_TYPE_LABEL, toDecide, useTenantRole, verifying, type Report, type VersionDetail } from "../../api";
import { useMe } from "../../App";
import DesignPicker, { type DesignDraft, type ThemeT } from "../../components/DesignPicker";
import PreviewTab, { PublishPanel } from "./PreviewTab";
import SchemaTab from "./SchemaTab";
import ValidationTab, { issuesQuery } from "./ValidationTab";
import VerifyStep from "./VerifyStep";
import VersionsTab, { useEditCopy } from "./VersionsTab";
import ApplyChangesBar from "./ApplyChangesBar";
import { useBuildDoneNotice } from "./buildNotice";
import { IconCheck } from "../../components/Icons";
import { Logo } from "../Theme";
import { Button, Loading, Spinner } from "../../components/Spinner";
import WizardFooter from "./WizardFooter";
import { reportTitle } from "../../reportName";
import { STEP, STEPS, type StepKey as Step } from "../../steps";
import { reportPath, workspacePath } from "../../paths";
import { lostTouch, pollWhile } from "../../polling";
import { NotFound, useTenantId, useWorkspaceSlug } from "../../workspace";

// The steps' names, numbers and order come from one definition (backend/app/steps.py).
const STEP_ORDER: Step[] = STEPS.map((s) => s.key);
// The report's pages: its steps, and /design (changing the design after the upload).
type Page = Step | "design";
export const STATUS_CLASS: Record<string, string> = {
  processing: "warn", failed: "bad", needs_review: "info", validation_issues: "bad", published: "ok", superseded: "",
};

export default function ReportPage() {
  // /{workspace}/reports/{report}[/{step}][?version=3][&item=12]
  const { report: reportRef = "", step: stepInPath } = useParams();
  const tenantId = useTenantId();
  const ws = useWorkspaceSlug();
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const location = useLocation();
  const qc = useQueryClient();
  const me = useMe().data;
  const { canEdit: isAdmin } = useTenantRole(me, tenantId);  // admins and editors
  const [deleteError, setDeleteError] = useState<string | null>(null);
  // The report the address names: from the workspace's list when it's loaded, else asked by name.
  const ref = useQuery({
    queryKey: ["report-ref", tenantId, reportRef],
    queryFn: async () => (await api<Report>(`/api/tenants/${tenantId}/reports/by-slug/${encodeURIComponent(reportRef)}`)).id,
    initialData: () => qc.getQueryData<{ reports: Report[] }>(["reports", tenantId])?.reports.find((r) => (r.slug ?? r.id) === reportRef)?.id,
    staleTime: Infinity,
  });
  const reportId = ref.data;
  const remove = useMutation({
    mutationFn: () => del(`/api/tenants/${tenantId}/reports/${reportId}`),
    onSuccess: async () => {
      await qc.invalidateQueries({ queryKey: ["reports", tenantId] });
      navigate(workspacePath(ws));
    },
    onError: (e: Error) => setDeleteError(e.message),
  });
  const report = useQuery({
    queryKey: ["report", reportId],
    queryFn: () => api<Report>(`/api/tenants/${tenantId}/reports/${reportId}`),
    enabled: !!reportId,
    refetchInterval: pollWhile<Report>((d) => d?.versions?.[0]?.status === "processing", 5000),
  });
  // The newest version has no ?version in the address; an older one is ?version=<its number>.
  const versions = report.data?.versions ?? [];
  const asked = params.get("version");
  const shown = (asked ? versions.find((x) => String(x.version_no) === asked) : undefined) ?? versions[0];
  const versionId = shown?.id;
  const older = shown && shown.id !== versions[0]?.id ? shown.version_no : undefined;
  const version = useQuery({
    queryKey: ["version", versionId],
    queryFn: async () => {
      const next = await api<VersionDetail>(`/api/tenants/${tenantId}/reports/${reportId}/versions/${versionId}`);
      const prev = qc.getQueryData<VersionDetail>(["version", versionId]);
      // A re-check started or finished: load the review list for the new state before
      // showing it, so the numbers, the agent cards and the list all change at once.
      if (prev && (prev.status !== next.status || prev.schema_sha256 !== next.schema_sha256))
        await qc.prefetchQuery(issuesQuery(tenantId!, reportId!, next));
      return next;
    },
    enabled: !!versionId && !!reportId,
    // (every 3 s: often enough for the progress bar, and half the load on the server of 1.5 s)
    refetchInterval: pollWhile<VersionDetail>((d) => d?.status === "processing", 3000),
  });
  const v = version.data;
  useBuildDoneNotice(v, report.data ? report.data.report_type === "general" ? report.data.company_name : `${report.data.company_name}: ${report.data.period_label}` : "Your report");
  const blocked = !!v && (v.status === "validation_issues" || v.status === "failed");
  // Opened fresh: Step 1 until it's done, then Review. (The design was chosen at upload.)
  const defaultStep: Step = !v || verifying(v) || blocked ? "verify" : v.published_at ? "publish" : "review";
  // An unknown step (an old link, say) opens the step this version is at. /design is not a step:
  // it's where a report's design is changed after the upload (from Review), shown under Review.
  const askedStep = (stepInPath ?? null) as Page | null;
  const designing = askedStep === "design";
  // Nothing to check (a document such as a portfolio or resume, or no figures at all) and nothing
  // flagged: no figure-check step. The build's progress shows until it's done, then the preview
  // with one Approve & publish button.
  const quick = !!v && !blocked && (report.data?.report_type === "general" || v.headline?.figures === 0);
  const resolved: Page = askedStep && (designing || STEP_ORDER.includes(askedStep as Step)) ? askedStep : defaultStep;
  const step: Page = quick && resolved === "verify" && !verifying(v) ? "review" : resolved;
  // Where a step is: this report's address with the step, the version when it's an older one,
  // the item picked on the review list, and a tab when one is asked for.
  const stepAddress = (s: Page, tab?: string) => {
    const n = new URLSearchParams(params);
    for (const k of ["version", "tab"]) n.delete(k);
    if (older !== undefined) n.set("version", String(older));
    if (tab) n.set("tab", tab);
    const q = n.toString();
    return { pathname: reportPath(ws, report.data ?? reportRef, s), search: q ? `?${q}` : "" };
  };
  const go = (s: Page, tab?: string) => { navigate(stepAddress(s, tab)); window.scrollTo(0, 0); };
  // Once a step is on screen it stays there: a re-check finishing (a status change) never
  // moves you to another step. The step goes into the address; you move on with the buttons.
  // An address naming the newest version, or none that exists, drops its ?version.
  const pinned = !!v && askedStep === step && (asked ?? undefined) === (older === undefined ? undefined : String(older));
  useEffect(() => {
    if (!v || pinned) return;
    const to = stepAddress(step, params.get("tab") ?? undefined);
    if (to.pathname !== location.pathname || to.search !== location.search) navigate(to, { replace: true });
  });

  // a report this workspace doesn't have reads as an address that doesn't exist
  if (ref.isError) return ref.error instanceof ApiError && ref.error.status === 404 ? <NotFound /> : <p className="error">{ref.error.message}</p>;
  if (report.isPending) return <><div className="sk sk-title" /><div className="sk sk-line" /><div className="sk sk-block" /></>;
  // A failed background refresh keeps the page as it was (the next poll retries); only a
  // report that never loaded shows the error.
  if (!report.data) return (
    <div className="card" role="alert">
      <p className="error" style={{ marginTop: 0 }}>{report.error?.message ?? "This report couldn't be loaded."}</p>
      <Button className="secondary" busy={report.isFetching} busyLabel="Trying again" onClick={() => report.refetch()}>Try again</Button>
    </div>
  );
  const r = report.data;
  const verifyDone = !!v && !verifying(v) && !blocked && !(v.status === "processing" && v.steps?.verify !== "done");
  // (changing the design is part of Review)
  const at = STEP_ORDER.indexOf(designing ? "review" : (step as Step));
  const source = designSourceOf(v, r);
  const steps: { key: Step; sub: string; state: "done" | "blocked" | "" }[] = [
    { key: "verify", sub: !v || verifying(v) ? "In progress" : blocked ? (v.status === "failed" ? "Failed" : `${toDecide(v)} to resolve`) : "All figures checked", state: verifyDone ? "done" : blocked ? "blocked" : "" },
    { key: "review", sub: `Design: ${DESIGN_SOURCE_LABEL[source] ?? DESIGN_SOURCE_LABEL.pdf}`, state: v?.published_at || (verifyDone && at > 1) ? "done" : "" },
    { key: "publish", sub: v?.is_live ? "Live" : r.live_version_id ? "Older version live" : "Not published", state: v?.is_live ? "done" : "" },
  ];
  const shownSteps = quick ? steps.filter((s) => s.key !== "verify") : steps;
  // (while a quick build runs, its progress shows under the preview's step)
  const currentKey: Step = designing ? "review" : quick && step === "verify" ? "review" : (step as Step);
  const back = designing ? { label: STEP.review.title, onClick: () => go("review") }
    : quick && at <= 1 ? undefined
    : at > 0 ? { label: STEP[STEP_ORDER[at - 1]].title, onClick: () => go(STEP_ORDER[at - 1]) } : undefined;

  return (
    <>
      <p className="crumbs"><Link to={workspacePath(ws)}>Reports</Link> / {r.report_type === "general" ? r.company_name : r.period_label}</p>
      <div className="page-head">
        <div>
          <h1>{reportTitle(r)}</h1>
          <p className="muted small">{r.report_type === "general" ? REPORT_TYPE_LABEL.general : r.company_name}{r.currency !== "XXX" ? ` · ${r.currency}` : ""}{r.reporting_unit ? ` · ${r.reporting_unit}` : ""}{v?.page_count ? ` · ${v.page_count} pages` : ""}</p>
        </div>
        <div className="btn-row">
          {isAdmin && (
            <Button className="link danger-link small" type="button" busy={remove.isPending} busyLabel="Deleting" onClick={() => {
              const name = reportTitle(r);
              const live = r.live_version_id ? " It will also come off your public site." : "";
              if (confirm(`Delete ${name}?${live} The audit log keeps a record of this.`)) remove.mutate();
            }}>
              Delete report
            </Button>
          )}
        </div>
      </div>
      {deleteError && <p className="error" role="alert">{deleteError}</p>}

      <nav className="stepper" aria-label="Steps">
        {shownSteps.map((s, i) => {
          const current = currentKey === s.key;
          const said = current ? "current step" : s.state === "done" ? "done" : s.state === "blocked" ? "needs attention" : "not started";
          return (
            <button key={s.key} className={`step ${current ? "active" : ""} ${s.state}`} onClick={() => go(s.key)} aria-current={current ? "step" : undefined}>
              <span className={`step-n ${!current && !s.state && i > shownSteps.findIndex((x) => x.key === currentKey) ? "upcoming" : ""}`} aria-hidden>
                {s.state === "done" ? <IconCheck size={14} /> : s.state === "blocked" ? "!" : i + 1}
              </span>
              <span><span className="step-t">{STEP[s.key].title}</span><span className="sr-only"> ({said})</span><br /><span className="step-s">{s.sub}</span></span>
            </button>
          );
        })}
      </nav>
      <div className="step-eyebrow">
        <p className="small muted">{designing ? "Change the colours and fonts of this page. It's rebuilt once, in the design you choose."
          : quick && step === "verify" ? "We're building your page from the PDF. When it's ready you'll preview it here, then publish it."
          : STEP[step as Step].help}</p>
      </div>

      {lostTouch(report.error) || lostTouch(version.error) ? (
        <p className="callout warn small" role="status">Lost touch with the server for a moment. Retrying automatically; nothing you've done is lost.</p>
      ) : v && (report.error ?? version.error) ? (
        <p className="callout warn small" role="status">{(report.error ?? version.error)!.message}</p>
      ) : null}
      {!v && version.isError && <p className="error">{version.error.message}</p>}
      {!v && !version.isError && <Loading label="Loading this version" />}
      {v && <ApplyChangesBar tenantId={tenantId!} report={r} version={v} />}
      {v && step === "verify" && <VerifyStep tenantId={tenantId!} report={r} version={v} onContinue={() => go("review")} />}
      {v && step === "design" && <DesignStep tenantId={tenantId!} report={r} version={v} isAdmin={isAdmin} back={back} onDone={() => go("review")} />}
      {v && step === "review" && <ReviewStep tenantId={tenantId!} report={r} version={v} back={back} isAdmin={isAdmin} quick={quick}
        onDesign={() => go("design")} onContinue={() => go("publish")} />}
      {v && step === "publish" && <PublishStep tenantId={tenantId!} report={r} version={v} isAdmin={isAdmin} back={back} onGo={go} />}
    </>
  );
}

type Back = { label: string; onClick: () => void } | undefined;

function DesignStep({ tenantId, report, version, isAdmin, back, onDone }: { tenantId: string; report: Report; version: VersionDetail; isAdmin: boolean; back: Back; onDone: () => void }) {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const ws = useWorkspaceSlug();
  const [err, setErr] = useState<string | null>(null);
  // What the picker currently shows; "dirty" means it differs from the design already applied.
  const [draft, setDraft] = useState<DesignDraft | null>(null);
  const [logoChanged, setLogoChanged] = useState(false);
  const settings = useQuery({ queryKey: ["settings", tenantId], queryFn: () => api<{ theme: ThemeT }>(`/api/tenants/${tenantId}/settings`) });
  const apply = useMutation({
    mutationFn: async ({ theme }: { theme: ThemeT; mode: string }) => {
      const { logo: _logo, ...override } = theme;
      return put<{ version_id: string | null }>(`/api/tenants/${tenantId}/reports/${report.id}/theme`, { theme_override: override });
    },
    onSuccess: async (res) => {
      await Promise.all(["report", "version", "settings", "reports"].map((k) => qc.invalidateQueries({ queryKey: [k] })));
      if (res.version_id) {
        // the version the design went into (a new one is the newest: no ?version)
        const fresh = qc.getQueryData<Report>(["report", report.id])?.versions ?? [];
        const built = fresh.find((x) => x.id === res.version_id);
        navigate(reportPath(ws, report, "review", { version: built && built.id !== fresh[0]?.id ? built.version_no : undefined }));
      }
      else onDone();
    },
    onError: (e: Error) => setErr(e.message),
  });
  // Memoised: the picker resets to `current` whenever it changes identity.
  const current = useMemo(() => settings.data && { ...settings.data.theme, ...(report.theme_override as Partial<ThemeT> | null ?? {}) } as ThemeT,
    [settings.data, report.theme_override]);
  const next = { label: `Next: ${STEP.review.title} →`, onClick: onDone };
  if (settings.isError) return <p className="error">{settings.error.message}</p>;
  if (!current) return <Loading label="Loading your design" />;
  if (!isAdmin) return (
    <>
      <p className="callout info">Only workspace admins can change the design. You can review the page in the next step.</p>
      <WizardFooter back={back} next={next} />
    </>
  );
  // a new logo is part of the design too: the page is rebuilt with it when you continue
  const changed = !!draft?.dirty || logoChanged;
  return (
    <div className="stack">
      {version.edition === "exact"
        ? <p className="callout info small" style={{ margin: 0 }}><strong>This report uses the Exact PDF look, so its pages stay exactly as printed.</strong> A
            new design changes what's around them: the header, menu, buttons, links and footer.</p>
        : <p className="muted small" style={{ margin: 0 }}>Only colours, fonts, spacing and your logo change. The figures, tables and structure stay the same.</p>}
      {err && <p className="error">{err}</p>}
      <Logo tenantId={tenantId} has={!!settings.data?.theme.logo} disabled={false}
        onChange={() => { setLogoChanged(true); qc.invalidateQueries({ queryKey: ["settings", tenantId] }); }} />
      <DesignPicker tenantId={tenantId} reportId={report.id} versionId={version.id}
        keepOwnDesign={!!report.theme_override && report.design_source !== "pdf"} current={current} busy={apply.isPending} hideApply onDraftChange={setDraft}
        applyLabel="Use this design and rebuild the page" onApply={(theme, opts) => apply.mutate({ theme, ...opts })} />
      <WizardFooter back={back}
        hint={changed ? report.live_version_id
          ? "Your changes go into a draft when you continue. Your live page stays as it is until you publish the draft."
          : "Your changes are applied when you continue, and the page is rebuilt in the new design." : "Keeping the current design. Change anything above to use a new one."}
        next={changed
          ? { label: "Apply design & review →", busy: apply.isPending, busyLabel: "Applying the design",
              onClick: () => apply.mutate(draft ? { theme: draft.theme, mode: draft.mode } : { theme: current, mode: "logo" }) }
          : next} />
    </div>
  );
}

function ReviewStep({ tenantId, report, version, back, isAdmin, quick, onDesign, onContinue }: { tenantId: string; report: Report; version: VersionDetail; back: Back; isAdmin: boolean; quick?: boolean; onDesign: () => void; onContinue: () => void }) {
  // Opens on the web page, or on the tab a link asked for (?tab=issues from Step 4's summary).
  const [params] = useSearchParams();
  const [tab, setTab] = useState<"page" | "issues" | "data">(() => {
    const t = params.get("tab");
    return t === "issues" || t === "data" ? t : "page";
  });
  const rebuilding = version.status === "processing";
  const open = toDecide(version);
  const [copyErr, setCopyErr] = useState<string | null>(null);
  const editCopy = useEditCopy(tenantId, report, setCopyErr);
  // A new design of the live page, its figures untouched: published from here, in one go.
  const direct = isAdmin && !!version.same_figures_as_live && version.status === "needs_review" && open === 0 && !version.disclaimer_problem;
  // Nothing to check: approving here publishes, in one step (the click is the review).
  const oneClick = !!quick && !direct && isAdmin && !version.published_at && !rebuilding && open === 0
    && !!version.validated_current && !version.disclaimer_problem;
  const noFigures = !!quick && !version.headline?.figures;
  const qc = useQueryClient();
  const publish = useMutation({
    mutationFn: () => post(`/api/tenants/${tenantId}/reports/${report.id}/versions/${version.id}/publish`, { confirm_reviewed: oneClick }),
    onSuccess: async () => {
      await Promise.all(["report", "version", "reports"].map((k) => qc.invalidateQueries({ queryKey: [k] })));
      onContinue();
    },
    onError: (e: Error) => setCopyErr(e.message),
  });
  return (
    <div className="stack">
      <div className="toolbar" style={{ justifyContent: "space-between" }}>
        <div className="seg" role="tablist" aria-label="Review">
          <button className={tab === "page" ? "active" : ""} onClick={() => setTab("page")}>Web page</button>
          {!noFigures && <button className={tab === "issues" ? "active" : ""} onClick={() => setTab("issues")}>Checks & issues{open ? ` (${open})` : ""}</button>}
          {!noFigures && <button className={tab === "data" ? "active" : ""} onClick={() => setTab("data")}>Extracted data</button>}
        </div>
        <span className="btn-row">
          {isAdmin && version.published_at && version.schema_sha256 && <Button className="secondary small" busy={editCopy.isPending} busyLabel="Making a copy to edit"
            title="Change the figures in a copy; the live page stays until you publish it" onClick={() => editCopy.mutate(version.id)}>Edit this page</Button>}
          {isAdmin && (!version.published_at || version.is_live) && <button type="button" className="secondary small" onClick={onDesign}>Change the design</button>}
        </span>
      </div>
      {copyErr && <p className="error small" role="alert">{copyErr}</p>}
      {report.live_version_id && !version.published_at && (
        <p className="callout info small" style={{ margin: 0 }}><strong>This is a draft. Your live page hasn't changed yet.</strong> Publish the draft to put these changes on it.</p>
      )}
      {rebuilding && <div className="callout info row" style={{ gap: 10 }}><Spinner label="Rebuilding" /> Updating the page and checking it. You can keep editing here; this view refreshes by itself.</div>}
      {tab === "page" && <PreviewTab tenantId={tenantId} report={report} version={version} hidePublish />}
      {tab === "issues" && <ValidationTab tenantId={tenantId} report={report} version={version} />}
      {tab === "data" && <SchemaTab tenantId={tenantId} report={report} version={version} />}
      <WizardFooter back={back}
        hint={oneClick ? "Check the page above against your PDF. Looks right? Approving puts it live on your site." : direct ? "Only the design changed. The figures are the same as on your live page, so there's nothing to verify again." : tab === "page" ? `Check that headings, tables and key numbers match the PDF.${isAdmin && !version.published_at ? " To correct a number, click it on the page." : ""} Looks right? Continue to approve and publish.` : "When you're happy with the page, continue to approve and publish."}
        extra={direct && <button type="button" className="link" onClick={onContinue}>{STEP.publish.title}: see details</button>}
        next={oneClick ? { label: STEP.publish.title, busy: publish.isPending, busyLabel: "Publishing", onClick: () => { setCopyErr(null); publish.mutate(); } }
          : direct ? { label: "Publish new design", busy: publish.isPending, busyLabel: "Publishing", onClick: () => { setCopyErr(null); publish.mutate(); } } : {
          label: `Next: ${STEP.publish.title} →`, onClick: onContinue,
          disabled: rebuilding || open > 0, waiting: rebuilding,
          reason: rebuilding ? undefined : `Resolve ${open} blocking figure${open === 1 ? "" : "s"} first (Checks & issues).`,
        }} />
    </div>
  );
}

function PublishStep({ tenantId, report, version, isAdmin, back, onGo }: { tenantId: string; report: Report; version: VersionDetail; isAdmin: boolean; back: Back; onGo: (s: Page, tab?: string) => void }) {
  const settings = useQuery({ queryKey: ["settings", tenantId], queryFn: () => api<{ site_origin: string }>(`/api/tenants/${tenantId}/settings`) });
  const ws = useWorkspaceSlug();
  const [copied, setCopied] = useState(false);
  const [copyErr, setCopyErr] = useState<string | null>(null);
  const editCopy = useEditCopy(tenantId, report, setCopyErr);
  const liveUrl = version.is_live && settings.data?.site_origin ? `${settings.data.site_origin}${report.public_path ?? report.path}` : null;
  const overviewUrl = liveUrl && version.has_overview ? `${liveUrl}overview/` : null;
  const copy = async () => {
    if (!liveUrl) return;
    try { await navigator.clipboard.writeText(liveUrl); setCopied(true); window.setTimeout(() => setCopied(false), 2000); }
    catch { window.prompt("Copy the link to the live page:", liveUrl); }
  };
  return (
    <div className="stack">
      <PublishPanel tenantId={tenantId} report={report} version={version} isAdmin={isAdmin}
        siteOrigin={settings.data?.site_origin} onGo={onGo} />
      <div className="card">
        <h2>Version history</h2>
        <VersionsTab tenantId={tenantId} report={report} current={version} />
      </div>
      {version.is_live ? (
        <WizardFooter back={back}
          hint={<>Your page is live. <Link to={workspacePath(ws)}>Back to all reports</Link></>}
          extra={<>
            {isAdmin && version.schema_sha256 && <Button className="secondary" busy={editCopy.isPending} busyLabel="Making a copy to edit"
              title="Change the figures or the design in a copy; the live page stays until you publish it" onClick={() => editCopy.mutate(version.id)}>Edit this page</Button>}
            {isAdmin && version.schema_sha256 && <button type="button" className="secondary" onClick={() => onGo("design")}
              title="Pick new colours and fonts; the live page stays until you publish them">Change the design</button>}
            {copyErr && <span className="error small" role="alert">{copyErr}</span>}
            {overviewUrl && <a className="button secondary" href={overviewUrl} target="_blank" rel="noreferrer">View overview ↗</a>}
            {liveUrl && <button type="button" className="secondary" onClick={copy} aria-live="polite">{copied ? <><IconCheck size={14} /> Copied</> : "Copy link"}</button>}
          </>}
          next={liveUrl ? { label: "View live page ↗", href: liveUrl } : { label: "View live page ↗", disabled: true, waiting: true, reason: "Getting the page address…" }} />
      ) : (
        <WizardFooter back={back}
          hint={version.published_at ? "This version was replaced by a newer one. Roll back from Version history to make it live again."
            : !isAdmin ? "A workspace admin approves and publishes this page."
            : version.status === "processing" || version.open_blocking > 0 || !version.validated_current || !!version.disclaimer_problem
              ? "Publishing unlocks once the items listed above are sorted."
              : version.same_figures_as_live ? "Last step: Approve and publish, above." : "Last step: tick the review box above, then Approve and publish."}
          next={!version.published_at && isAdmin ? {
            // the Approve button is in the panel at the top: take people to it, never a dead end
            label: `Go to ${STEP.publish.title} ↑`,
            onClick: () => document.getElementById("publish-panel")?.scrollIntoView({ behavior: "smooth", block: "start" }),
          } : undefined} />
      )}
    </div>
  );
}
