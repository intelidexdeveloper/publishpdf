/* The building blocks of the Usage, Plans and Billing pages: summary tiles with a meter, titled
 * card sections, rows with a right-aligned action, a switch, a dialog, and the two dialogs the
 * pages open (the plans, and buying a credit pack through Razorpay). */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useEffect, useId, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api, post, useTenantRole } from "../api";
import { useMe } from "../App";
import { workspacePath } from "../paths";
import { useWorkspaceSlug } from "../workspace";
import { type Order, payOrder } from "../checkout";
import { creditsN, pagesFor, pagesN } from "../allowance";
import { ChangePlanCard, type Feature, inr, PAY_OFF, type PlanState, utcDay } from "../pages/Credits";
import { IconClose, IconGauge, IconLock } from "./Icons";
import { Button } from "./Spinner";

export interface Pack { credits: number; price_inr: number; per_credit_inr: number }
export interface AutoReload { enabled: boolean; below: number | null; pack: number | null; charging: boolean; note: string }
/** `balance`: bought AI credits left; `pages`: bought pages left. A pack adds both. */
export interface CreditsState { balance: number; pages?: number; packs: Pack[]; payments_ready: boolean; auto_reload: AutoReload }

export function BillingPage({ title, intro, aside, children }: { title: string; intro: string; aside?: ReactNode; children: ReactNode }) {
  return (
    <div className="billing-page">
      <header className={`bp-head${aside ? " with-aside" : ""}`}>
        <div className="bp-head-text">
          <h1>{title}</h1>
          <p className="muted">{intro}</p>
        </div>
        {aside}
      </header>
      {children}
    </div>
  );
}

/** A titled card. `icon` sits in a tinted chip before the title; `sub` is a line under it. */
export function Section({ title, sub, icon, action, children, id, className = "" }: {
  title: string; sub?: ReactNode; icon?: ReactNode; action?: ReactNode; children: ReactNode; id?: string; className?: string;
}) {
  const auto = useId();
  const hid = id ?? auto;
  return (
    <section className={`bp-section ${className}`} aria-labelledby={hid}>
      <div className="bp-section-head">
        {icon && <span className="bp-chip" aria-hidden>{icon}</span>}
        <div className="bp-section-title">
          <h2 id={hid}>{title}</h2>
          {sub && <p className="muted">{sub}</p>}
        </div>
        {action && <div className="bp-section-action">{action}</div>}
      </div>
      <div className="bp-section-body">{children}</div>
    </section>
  );
}

/** A summary tile: what it is, the figure, a line under it, and an action or meter at the foot. */
export function Stat({ icon, label, value, unit, sub, foot, tone }: {
  icon: ReactNode; label: string; value: ReactNode; unit?: ReactNode; sub?: ReactNode; foot?: ReactNode; tone?: "accent";
}) {
  return (
    <div className={`bp-stat${tone ? ` ${tone}` : ""}`}>
      <div className="bp-stat-head"><span className="bp-chip" aria-hidden>{icon}</span><span className="bp-stat-label">{label}</span></div>
      <div className="bp-stat-value">{value}{unit && <span className="bp-stat-unit">{unit}</span>}</div>
      {sub && <div className="bp-stat-sub">{sub}</div>}
      {foot && <div className="bp-stat-foot">{foot}</div>}
    </div>
  );
}

/** How much of an allowance is left, coloured as it runs low (under 50% amber, under 20% red). */
export function Meter({ left, label }: { left: number; label: string }) {
  const tone = left < 20 ? "low" : left < 50 ? "mid" : "";
  return <div className={`bp-bar ${tone}`} role="img" aria-label={label}><span style={{ width: `${Math.max(0, Math.min(100, left))}%` }} /></div>;
}

/** One of the plan's two allowances as a card: what is left (big), what was used, when it comes
 *  back, and, when it is used up, what happens now and the way out. */
function AllowanceMeter({ plan, title, unit, limit, used, remaining, added, onBuy, onPlans }: {
  plan: PlanState; title: string; unit: string; limit: number | null; used: number; remaining: number | null; added: number;
  onBuy?: () => void; onPlans?: () => void;
}) {
  const trial = plan.trial && !plan.trial.ended ? plan.trial : null;
  const n = (x: number) => x.toLocaleString();
  if (limit === null || remaining === null) {
    return (
      <div className="bp-stat bp-meter">
        <div className="bp-stat-head"><span className="bp-chip" aria-hidden><IconGauge size={17} /></span><span className="bp-stat-label">{title}</span></div>
        <div className="bp-stat-value">{n(used)}<span className="bp-stat-unit">{unit} used</span></div>
        <div className="bp-stat-sub">Your plan has no monthly limit.</div>
      </div>
    );
  }
  const left = Math.max(0, remaining);
  const pct = limit > 0 ? Math.round((left / limit) * 100) : 0;
  const out = left <= 0;
  const state = out ? { label: "Used up", cls: "bad" } : pct < 20 ? { label: "Running low", cls: "warn" } : { label: `${pct}% left`, cls: "ok" };
  const back = trial ? `They're for the whole trial, until ${utcDay(trial.ends_at)}.`
    : `Resets to ${n(limit)} on ${utcDay(plan.renews_on)} (in ${timeUntil(plan.renews_on)}). Unused ones don't carry over.`;
  return (
    <div className={`bp-stat bp-meter${out ? " out" : pct < 20 ? " low" : ""}`}>
      <div className="bp-stat-head">
        <span className="bp-chip" aria-hidden><IconGauge size={17} /></span><span className="bp-stat-label">{title}</span>
        <span className={`bp-pill ${state.cls}`}>{state.label}</span>
      </div>
      <div className="bp-stat-value">{n(left)}<span className="bp-stat-unit">of {n(limit)} {unit} left</span></div>
      <Meter left={pct} label={`${n(left)} of ${n(limit)} ${unit} left`} />
      <div className="bp-stat-sub">{n(used)} used · {back}</div>
      {out && (
        <div className="bp-meter-out" role="status">
          {added > 0
            ? <><strong>Now using {unit} you added.</strong> {n(added)} left; new PDFs carry on.</>
            : <><strong>New PDFs are paused{trial ? "" : ` until ${utcDay(plan.renews_on)}`}.</strong> Pages you published stay online.</>}
          {(onBuy || onPlans) && (
            <div className="bp-meter-actions">
              {onPlans && <button type="button" className="primary pill sm" onClick={onPlans}>{trial ? "Choose a plan" : "Upgrade"}</button>}
              {onBuy && !trial && <button type="button" className="secondary pill sm" onClick={onBuy}>Top up</button>}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

type MeterProps = { plan: PlanState; onBuy?: () => void; onPlans?: () => void };
/** The plan's PDF pages: each PDF uploaded uses the pages it has. */
export function PageMeter({ plan, ...on }: MeterProps) {
  const p = plan.pages;
  // (a server from before pages were counted on their own doesn't send them)
  return p ? <AllowanceMeter plan={plan} title={plan.trial ? "Trial pages" : "Pages this month"} unit="pages" {...p} {...on} /> : null;
}
/** The plan's AI credits: what the AI work on its PDFs really used. */
export function CreditMeter({ plan, ...on }: MeterProps) {
  const a = plan.allowance;
  return <AllowanceMeter plan={plan} title={plan.trial ? "Trial AI credits" : "AI credits this month"} unit="AI credits"
    limit={a.limit} used={a.used} remaining={a.remaining} added={a.balance} {...on} />;
}

/** A feature the workspace's plan doesn't include: what it is, the plan it comes with, and the plans. */
export function LockedFeature({ plan, feature, title, children, onPlans }: {
  plan: PlanState | undefined; feature: Feature; title: string; children: ReactNode; onPlans: () => void;
}) {
  const need = plan?.feature_plans?.[feature] ?? "a paid";
  return (
    <section className="bp-locked" aria-label={`${title} is locked`}>
      <span className="bp-chip lg" aria-hidden><IconLock size={22} /></span>
      <div className="bp-locked-main">
        <h2>{title} <span className="bp-pill">{need} plan</span></h2>
        <p className="muted">{children}</p>
      </div>
      <button type="button" className="primary pill" onClick={onPlans}>See plans</button>
    </section>
  );
}

/** Whether the plan unlocks a feature (unknown, while it loads, counts as unlocked). */
export const unlocked = (plan: PlanState | undefined, f: Feature) => plan?.features?.[f] ?? true;

/** One line of a section: what it is on the left, its action on the right. */
export function Row({ label, detail, action, className = "" }: { label: ReactNode; detail?: ReactNode; action?: ReactNode; className?: string }) {
  return (
    <div className={`bp-row ${className}`}>
      <div className="bp-row-main">
        <div className="bp-row-label">{label}</div>
        {detail && <div className="bp-row-detail muted">{detail}</div>}
      </div>
      {action && <div className="bp-row-action">{action}</div>}
    </div>
  );
}

export function Toggle({ on, onChange, label, disabled }: { on: boolean; onChange: (v: boolean) => void; label: string; disabled?: boolean }) {
  return (
    <button type="button" role="switch" aria-checked={on} aria-label={label} disabled={disabled}
      className={`bp-switch${on ? " on" : ""}`} onClick={() => onChange(!on)}>
      <span className="bp-knob" />
    </button>
  );
}

export function Modal({ title, onClose, children, wide }: { title: string; onClose: () => void; children: ReactNode; wide?: boolean }) {
  const ref = useRef<HTMLDivElement>(null);
  const hid = useId();
  useEffect(() => {
    const before = document.activeElement as HTMLElement | null;
    ref.current?.focus();
    const key = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    document.addEventListener("keydown", key);
    return () => { document.removeEventListener("keydown", key); before?.focus?.(); };
  }, [onClose]);
  return (
    <div className="bp-overlay" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className={`bp-dialog${wide ? " wide" : ""}`} role="dialog" aria-modal="true" aria-labelledby={hid} tabIndex={-1} ref={ref}>
        <div className="bp-dialog-head">
          <h2 id={hid}>{title}</h2>
          <button type="button" className="bp-icon-btn" onClick={onClose} aria-label="Close"><IconClose /></button>
        </div>
        {children}
      </div>
    </div>
  );
}

export function PlansDialog({ tenantId, plan, isAdmin, onClose }: { tenantId: string; plan: PlanState; isAdmin: boolean; onClose: () => void }) {
  return (
    <Modal title="Plans" onClose={onClose} wide>
      <ChangePlanCard tenantId={tenantId} data={plan} isAdmin={isAdmin} />
    </Modal>
  );
}

/** Asked when the plan has no room for what was tried (an upload after the trial, a fourth PDF in
 *  a day, more pages than are left, no AI credits left): why, and the plans to choose from. */
export function UpgradeDialog({ tenantId, reason, onClose }: { tenantId: string; reason: string; onClose: () => void }) {
  const me = useMe().data;
  const { isAdmin } = useTenantRole(me, tenantId);
  const ws = useWorkspaceSlug();
  const plan = useQuery({ queryKey: ["plan", tenantId], queryFn: () => api<PlanState>(`/api/tenants/${tenantId}/plan`) });
  return (
    <Modal title="Upgrade to keep going" onClose={onClose} wide>
      <div className="callout warn upgrade-reason" role="alert">{reason}</div>
      {!isAdmin && <p className="muted small">Ask an admin of this workspace to choose a plan.</p>}
      {plan.data ? <ChangePlanCard tenantId={tenantId} data={plan.data} isAdmin={isAdmin} />
        : plan.isError ? <p className="error">{plan.error.message}</p> : <p className="muted small">Loading plans…</p>}
      <p className="small upgrade-more">
        <Link to={workspacePath(ws, "plans")} onClick={onClose}>Compare plans and top-ups</Link> · <a href="/pricing" target="_blank" rel="noreferrer">Pricing page</a>
      </p>
    </Modal>
  );
}

type Notice = { kind: "info" | "ok" | "bad"; body: ReactNode } | null;
interface PackPaid { counted: boolean; credits: CreditsState; plan_state: PlanState }

/** Pick a top-up (a pack of pages and AI credits) and pay for it: Continue opens Razorpay's checkout straight away. The server prices the
 * pack; the credits are added only after it has checked Razorpay's signature. A failed or
 * closed checkout says so, adds nothing, and Pay tries again with a new order. */
export function BuyCreditsDialog({ tenantId, credits, onClose }: { tenantId: string; credits: CreditsState; onClose: () => void }) {
  const qc = useQueryClient();
  const base = `/api/tenants/${tenantId}`;
  const [pick, setPick] = useState<number | null>(credits.packs[0]?.credits ?? null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<Notice>(null);
  const chosen = credits.packs.find((p) => p.credits === pick) ?? null;
  const refresh = () => {
    for (const k of ["credits", "plan", "transactions", "credit-history", "page-history"]) qc.invalidateQueries({ queryKey: [k, tenantId] });
  };

  async function pay() {
    if (!chosen) return;
    setNotice(null);
    setBusy(true);
    let order: Order;
    try {
      order = await post<Order>(`${base}/credits/checkout`, { credits: chosen.credits });
    } catch (e) {
      setBusy(false);
      setNotice({ kind: "bad", body: (e as Error).message });
      return;
    }
    await payOrder<PackPaid>(base, order, {
      paid: (out) => {
        setBusy(false);
        qc.setQueryData(["credits", tenantId], out.credits);
        qc.setQueryData(["plan", tenantId], out.plan_state);
        refresh();
        setNotice({ kind: "ok", body: <><strong>Payment received.</strong> {pagesN(pagesFor(chosen.credits))} and {creditsN(chosen.credits)} were added; you now
          have {pagesN(out.credits.pages ?? 0)} and {creditsN(out.credits.balance)} added.</> });
      },
      failed: (why) => {
        setNotice({ kind: "bad", body: <><strong>The payment didn't go through.</strong> {why} Nothing was added. If money left
          your account, Razorpay refunds it automatically.</> });
      },
      closed: (afterFailure) => {
        setBusy(false);
        // Closed without paying: said in the same words as a plan's closed checkout.
        if (!afterFailure) setNotice({ kind: "info", body: "Checkout closed. You weren't charged and nothing was added; you can pay again." });
        refresh();
      },
      error: (m) => { setBusy(false); setNotice({ kind: "bad", body: m }); refresh(); },
    });
  }

  return (
    <Modal title="Top up" onClose={onClose}>
      <p className="muted small" style={{ marginTop: 0 }}>
        Each top-up adds pages and AI credits. They're used after your plan's own run out, and they don't expire. You pay through
        Razorpay's secure checkout; PublishPDF never sees your payment details.
      </p>
      {credits.packs.length === 0 ? (
        <p className="callout info small">Top-ups aren't on sale yet.</p>
      ) : (
        <div className="bp-packs" role="radiogroup" aria-label="Top-ups">
          {credits.packs.map((p) => (
            <label key={p.credits} className={`bp-pack${pick === p.credits ? " on" : ""}`}>
              <input type="radio" name="pack" checked={pick === p.credits} disabled={busy} onChange={() => { setPick(p.credits); setNotice(null); }} />
              <span className="bp-pack-n">{pagesN(pagesFor(p.credits))}</span>
              <span className="small">+ {creditsN(p.credits)}</span>
              <span className="bp-pack-p">{inr(p.price_inr)}</span>
              <span className="muted small">{inr(p.price_inr / pagesFor(p.credits), 2)} per page</span>
            </label>
          ))}
        </div>
      )}
      {notice && <div className={`callout ${notice.kind} small`} role="status" style={{ margin: "14px 0 0" }}>{notice.body}</div>}
      <div className="bp-dialog-foot">
        <button type="button" className="secondary pill" disabled={busy} onClick={onClose}>Close</button>
        <Button className="primary pill" busy={busy} busyLabel="Opening Razorpay checkout" disabled={!chosen || !credits.payments_ready}
          onClick={() => { void pay(); }}>
          {chosen ? `Continue to pay ${inr(chosen.price_inr)}` : "Continue"}
        </Button>
      </div>
      {!credits.payments_ready && <p className="muted small" style={{ margin: "8px 0 0" }}>{PAY_OFF}</p>}
    </Modal>
  );
}

export const shortDate = (iso: string) => new Date(iso).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });

/** "24d 5h" until a moment; "less than an hour" when it's close. */
export function timeUntil(iso: string, now = Date.now()): string {
  const ms = Math.max(0, new Date(iso).getTime() - now);
  const d = Math.floor(ms / 86_400_000);
  const h = Math.floor((ms % 86_400_000) / 3_600_000);
  if (d === 0 && h === 0) return "less than an hour";
  return d > 0 ? `${d}d ${h}h` : `${h}h`;
}
