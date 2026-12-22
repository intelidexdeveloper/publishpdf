import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useSearchParams } from "react-router-dom";
import { api, put, useTenantRole } from "../api";
import { useMe } from "../App";
import {
  BillingPage, BuyCreditsDialog, CreditMeter, type CreditsState, PageMeter, PlansDialog, Row, Section, shortDate, Stat, Toggle,
} from "../components/BillingUi";
import { IconCard, IconChart, IconDocument, IconGauge, IconLayers, IconShield, IconSparkle } from "../components/Icons";
import { Button, SkeletonRows } from "../components/Spinner";
import Usage from "../components/Usage";
import { creditsN, pagesFor, pagesN } from "../allowance";
import { inr, type PlanState, utcDay } from "./Credits";
import { ReportLink, useTenantId } from "../workspace";

interface CreditUse {
  at: string; credits: number; balance_after: number; feature: string; label: string; model: string;
  report: string | null; report_id: string | null;
}

interface PageUse {
  at: string; pages: number; from_added: number; version_no: number | null; report: string | null; report_id: string | null;
}

/** Usage: the plan and its two allowances, PDF pages and AI credits; top-ups (with automatic
 * reload); the PDFs that used the pages and the AI work that used added credits. The Analytics tab
 * is AI use over time by feature, PDF or model. */
export default function UsagePage() {
  const tenantId = useTenantId();
  const [params, setParams] = useSearchParams();
  const tab = params.get("tab") === "analytics" ? "analytics" : "overview";
  const base = `/api/tenants/${tenantId}`;
  const plan = useQuery({ queryKey: ["plan", tenantId], queryFn: () => api<PlanState>(`${base}/plan`) });
  return (
    <BillingPage title="Usage" intro="Track your usage and check your limits">
      <div className="bp-tabs" role="tablist" aria-label="Usage">
        {(["overview", "analytics"] as const).map((t) => (
          <button key={t} type="button" role="tab" aria-selected={tab === t} className={tab === t ? "on" : ""}
            onClick={() => setParams(t === "overview" ? {} : { tab: t }, { replace: true })}>
            {t === "overview" ? "Overview" : "Analytics"}
          </button>
        ))}
      </div>
      {tab === "overview" ? <Overview tenantId={tenantId!} plan={plan.data} planError={plan.error?.message} />
        : <div className="bp-analytics"><Usage tenantId={tenantId!} plan={plan.data} /></div>}
    </BillingPage>
  );
}

/** What used the credits, as an icon: AI layout, AI checks, AI reading (OCR), anything else. */
function featureIcon(feature: string) {
  if (feature.includes("layout") || feature.includes("design")) return <IconDocument size={16} />;
  if (feature.includes("check") || feature.includes("verify")) return <IconShield size={16} />;
  if (feature.includes("ocr") || feature.includes("read") || feature.includes("label")) return <IconChart size={16} />;
  return <IconSparkle size={16} />;
}

function planLine(plan: PlanState): string {
  const p = plan.plan_info;
  if (plan.trial) return plan.trial.ended ? `Ended on ${utcDay(plan.trial.ends_at)}` : `${plan.trial.days_left} ${plan.trial.days_left === 1 ? "day" : "days"} left · ${plan.trial.pdfs_today} of ${plan.trial.daily_pdfs} PDFs today`;
  if (plan.next) return `${plan.next.name} from ${utcDay(plan.next.starts_at)}`;
  if (p?.price_inr_month) return `${inr(p.price_inr_month)} / month${plan.paid_through ? ` · paid through ${utcDay(plan.paid_through)}` : ""}`;
  if (p?.price_inr_month === 0) return "Free";
  return "Set up for you by PublishPDF";
}

function Overview({ tenantId, plan, planError }: { tenantId: string; plan: PlanState | undefined; planError?: string }) {
  const me = useMe().data;
  const { isAdmin } = useTenantRole(me, tenantId);
  const base = `/api/tenants/${tenantId}`;
  const credits = useQuery({ queryKey: ["credits", tenantId], queryFn: () => api<CreditsState>(`${base}/credits`) });
  const history = useQuery({ queryKey: ["credit-history", tenantId],
    queryFn: () => api<{ total: number; items: CreditUse[] }>(`${base}/credits/history?limit=20`) });
  const pages = useQuery({ queryKey: ["page-history", tenantId],
    queryFn: () => api<{ total: number; items: PageUse[] }>(`${base}/pages/history?limit=20`) });
  const [dialog, setDialog] = useState<"plans" | "buy" | null>(null);
  return (
    <>
      <div className="bp-stats four" aria-label="Summary">
        {planError ? <p className="error small">{planError}</p> : !plan ? <><div className="bp-stat"><SkeletonRows rows={2} label="Loading your plan" /></div><div className="bp-stat" /></> : (
          <>
            <Stat icon={<IconLayers />} label="Your plan" value={plan.plan_info?.name ?? "Custom plan"} sub={planLine(plan)}
              foot={<button type="button" className="secondary pill sm" onClick={() => setDialog("plans")}>{plan.trial ? "Choose a plan" : "Change plan"}</button>} />
            <PageMeter plan={plan} onPlans={() => setDialog("plans")} onBuy={isAdmin ? () => setDialog("buy") : undefined} />
            <CreditMeter plan={plan} onPlans={() => setDialog("plans")} onBuy={isAdmin ? () => setDialog("buy") : undefined} />
          </>
        )}
        {credits.isError ? <p className="error small">{credits.error.message}</p> : !credits.data ? <div className="bp-stat"><SkeletonRows rows={2} label="Loading top-ups" /></div> : (
          <Stat icon={<IconCard />} label="Top-ups left" value={(credits.data.pages ?? 0).toLocaleString()} unit="pages"
            sub={`+ ${creditsN(credits.data.balance)}. Used after your plan's own; they never expire.`}
            foot={isAdmin && <button type="button" className="secondary pill sm" onClick={() => setDialog("buy")}>Top up</button>} />
        )}
      </div>

      <Section title="Pages used" icon={<IconDocument size={17} />} sub="Each PDF you uploaded and the pages it used, newest first"
        action={(pages.data?.total ?? 0) > 0 && <span className="bp-count">{pages.data!.total.toLocaleString()}</span>}>
        {pages.isError ? <p className="error small">{pages.error.message}</p> : !pages.data ? <SkeletonRows rows={3} label="Loading pages used" />
          : pages.data.items.length === 0 ? (
            <div className="bp-empty">
              <span className="bp-empty-icon" aria-hidden><IconDocument size={22} /></span>
              <strong>No pages used yet</strong>
              <span className="muted small">When you upload a PDF, it shows up here with the number of pages it used.</span>
            </div>
          ) : (
            <ul className="bp-list bp-uses">
              {pages.data.items.map((h, i) => (
                <li key={i} className="bp-row">
                  <span className="bp-row-icon" aria-hidden><IconDocument size={16} /></span>
                  <div className="bp-row-main">
                    <div className="bp-row-label">{h.report && h.report_id ? <ReportLink tenantId={tenantId} reportId={h.report_id}>{h.report}</ReportLink> : h.report ?? "A deleted PDF"}</div>
                    <div className="bp-row-detail muted">{shortDate(h.at)}{(h.version_no ?? 1) > 1 && ` · version ${h.version_no}`}{h.report && !h.report_id && " · deleted"}</div>
                  </div>
                  <div className="bp-row-action bp-use-n">
                    <span className="bp-num">{pagesN(h.pages)}</span>
                    {h.from_added > 0 && <span className="muted small">{h.from_added.toLocaleString()} from top-ups</span>}
                  </div>
                </li>
              ))}
            </ul>
          )}
      </Section>

      <Section title="Added AI credits used" icon={<IconGauge size={17} />} sub="AI work paid for with credits you added, newest first"
        action={(history.data?.total ?? 0) > 0 && <span className="bp-count">{history.data!.total.toLocaleString()}</span>}>
        {history.isError ? <p className="error small">{history.error.message}</p> : !history.data ? <SkeletonRows rows={3} label="Loading added credits used" />
          : history.data.items.length === 0 ? (
            <div className="bp-empty">
              <span className="bp-empty-icon" aria-hidden><IconGauge size={22} /></span>
              <strong>No added credits used yet</strong>
              <span className="muted small">When AI work runs after your plan's credits run out, each use shows up here.</span>
            </div>
          ) : (
            <ul className="bp-list bp-uses">
              {history.data.items.map((h, i) => (
                <li key={i} className="bp-row">
                  <span className="bp-row-icon" aria-hidden>{featureIcon(h.feature)}</span>
                  <div className="bp-row-main">
                    <div className="bp-row-label">{h.label}</div>
                    <div className="bp-row-detail muted">
                      {shortDate(h.at)}{h.report && <> · {h.report_id ? <ReportLink tenantId={tenantId!} reportId={h.report_id}>{h.report}</ReportLink> : h.report}</>}
                    </div>
                  </div>
                  <div className="bp-row-action bp-use-n">
                    <span className="bp-num">−{h.credits.toFixed(1)}</span>
                    <span className="muted small">{creditsN(h.balance_after)} left</span>
                  </div>
                </li>
              ))}
            </ul>
          )}
      </Section>

      <div className="bp-pair">
        <Section title="Automatic reload" sub="Top up before you run out">
          {credits.data ? <AutoReloadRow tenantId={tenantId} data={credits.data} isAdmin={isAdmin} /> : <SkeletonRows rows={1} label="Loading automatic reload" />}
        </Section>
        <Section title="How it's counted">
          <ol className="bp-steps">
            <li><strong>Pages are your PDF's pages.</strong> <span className="muted">A 50-page PDF uses 50. Changing its design, building it again or a build that fails uses none.</span></li>
            <li><strong>AI credits are for the AI's work.</strong> <span className="muted">Dense tables need more than light pages. Every upload shows an estimate before it runs.</span></li>
            <li><strong>Your plan's first, then top-ups.</strong> <span className="muted">{plan?.trial ? "The trial's last for the whole trial." : "Your plan's start again each month."} A new PDF needs both pages and credits.</span></li>
          </ol>
        </Section>
      </div>

      {dialog === "plans" && plan && <PlansDialog tenantId={tenantId} plan={plan} isAdmin={isAdmin} onClose={() => setDialog(null)} />}
      {dialog === "buy" && credits.data && <BuyCreditsDialog tenantId={tenantId} credits={credits.data} onClose={() => setDialog(null)} />}
    </>
  );
}

/** The automatic reload switch and its settings (the balance to reload below, the pack). It is
 * saved as chosen; it only charges once recurring payments are on (the note says so). */
function AutoReloadRow({ tenantId, data, isAdmin }: { tenantId: string; data: CreditsState; isAdmin: boolean }) {
  const qc = useQueryClient();
  const a = data.auto_reload;
  const [open, setOpen] = useState(false);                 // switched on here, not saved yet
  const [below, setBelow] = useState(a.below === null ? "" : String(a.below));
  const [pack, setPack] = useState<number | null>(a.pack ?? data.packs[0]?.credits ?? null);
  const save = useMutation({
    mutationFn: (body: { enabled: boolean; below: number | null; pack: number | null }) =>
      put<CreditsState>(`/api/tenants/${tenantId}/credits/auto-reload`, body),
    onSuccess: (out) => { qc.setQueryData(["credits", tenantId], out); setOpen(false); },
  });
  const n = below.trim() === "" ? Number.NaN : Number(below);
  const valid = Number.isInteger(n) && n >= 0 && pack !== null;
  const on = a.enabled || open;
  const unsaved = open || (a.enabled && (n !== a.below || pack !== a.pack));
  return (
    <div className="bp-reload">
      <Row label={<strong>{on ? "On" : "Off"}</strong>}
        detail="Automatically top up when your added AI credits drop below the minimum you set"
        action={<Toggle label="Automatic reload" on={on} disabled={!isAdmin || save.isPending || data.packs.length === 0}
          onChange={(v) => { if (v) setOpen(true); else if (open) setOpen(false); else save.mutate({ enabled: false, below: a.below, pack: a.pack }); }} />} />
      {on && (
        <div className="bp-reload-set">
          <label>When added AI credits drop below
            <input type="number" min={0} step={1} inputMode="numeric" value={below} disabled={!isAdmin} placeholder="0"
              onChange={(e) => setBelow(e.target.value)} aria-label="Minimum added AI credits" />
            , add
          </label>
          <select value={pack ?? ""} disabled={!isAdmin} onChange={(e) => setPack(Number(e.target.value))} aria-label="Top-up to add">
            {data.packs.map((p) => <option key={p.credits} value={p.credits}>{pagesN(pagesFor(p.credits))} + {creditsN(p.credits)} · {inr(p.price_inr)}</option>)}
          </select>
          {unsaved && isAdmin && (
            <Button className="primary pill" busy={save.isPending} busyLabel="Saving" disabled={!valid}
              onClick={() => save.mutate({ enabled: true, below: n, pack })}>Save</Button>
          )}
        </div>
      )}
      {on && <p className="callout info small bp-note" role="note">{a.note}</p>}
      {save.isError && <p className="error small">{save.error.message}</p>}
    </div>
  );
}
