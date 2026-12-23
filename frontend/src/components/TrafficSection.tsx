import type { ReactNode } from "react";
import { workspacePath } from "../paths";
import type { PlanState } from "../pages/Credits";
import { utcDay } from "../pages/Credits";
import { useWorkspaceSlug } from "../workspace";
import { Link } from "react-router-dom";
import { Meter, Section } from "./BillingUi";
import { IconChart } from "./Icons";

const n = (x: number) => x.toLocaleString("en-US");
const views = (x: number) => `${n(x)} page view${x === 1 ? "" : "s"}`;
const day = (s: string) => new Date(`${s}T00:00:00Z`).toLocaleDateString("en-GB", { day: "numeric", month: "short", timeZone: "UTC" });

/** The published site's page views against what the plan covers (backend/app/traffic.py), with its
 *  busiest day, and the plan that covers it when it needs a bigger one. */
export default function TrafficSection({ plan, onPlans, analytics }: { plan: PlanState; onPlans: () => void; analytics?: boolean }) {
  const ws = useWorkspaceSlug();
  const t = plan.traffic!;
  const trial = !!plan.trial;
  const left = t.limit ? Math.round((100 * (t.remaining ?? 0)) / t.limit) : 100;
  const bigger = plan.plans.find((p) => p.key === t.upgrade_to && p.key !== plan.plan);
  const covers = bigger?.views_month ? ` ${bigger.name} covers ${n(bigger.views_month)} a month.` : "";
  const said: Partial<Record<typeof t.status, ReactNode>> = {
    over: <><strong>Your site has more traffic than your plan covers.</strong> Your pages stay online. Move to a bigger plan to cover it.{covers}</>,
    near: <><strong>Your site has used {100 - left}% of its page views.</strong>{covers}</>,
    fast: <><strong>At this pace your site will pass its limit this month</strong> (about {views(t.projected ?? 0)}).{covers}</>,
  };
  const pill = { over: ["bad", "Over your plan"], near: ["warn", "Running low"], fast: ["warn", "Growing fast"], ok: ["ok", `${left}% left`], none: null }[t.status];
  return (
    <Section title={trial ? "Site traffic in your trial" : "Site traffic this month"} icon={<IconChart size={17} />} sub="Pages of your published site that people opened"
      action={pill && <span className={`bp-pill ${pill[0]}`}>{pill[1]}</span>}>
      <div className="bp-traffic">
        <div className="bp-stat-value">{n(t.used)}<span className="bp-stat-unit">{t.limit ? `of ${views(t.limit)}` : `page view${t.used === 1 ? "" : "s"}`}</span></div>
        {t.limit !== null && <Meter left={left} label={`${n(t.remaining ?? 0)} of ${views(t.limit)} left`} />}
        <p className="muted small">
          {t.busiest && <>Busiest day: {day(t.busiest.day)}, {views(t.busiest.views)}{t.busiest.spike && t.usual_day !== null && <> <span className="bp-pill warn">Traffic spike</span> a usual day has {n(t.usual_day)}</>}. </>}
          {t.limit !== null && !trial && <>Starts again on {utcDay(plan.renews_on)}. </>}
          {analytics && <Link to={workspacePath(ws, "analytics")}>See Analytics</Link>}
        </p>
        {said[t.status] && (
          <div className="bp-meter-out" role="status">
            {said[t.status]}
            <div className="bp-meter-actions"><button type="button" className="primary pill sm" onClick={onPlans}>{trial ? "Choose a plan" : "See plans"}</button></div>
          </div>
        )}
      </div>
    </Section>
  );
}
