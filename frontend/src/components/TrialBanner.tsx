import { useQuery } from "@tanstack/react-query";
import { Link, useLocation } from "react-router-dom";
import { api } from "../api";
import { type PlanState } from "../pages/Credits";
import { workspacePath } from "../paths";

/** A line over every workspace page while it is on the free trial: what is left of it, and the
 *  way to the plans. Nothing on a paid plan, nor on the Plans page (its heading shows the trial). */
export default function TrialBanner({ tenantId, slug }: { tenantId: string; slug: string }) {
  const plan = useQuery({ queryKey: ["plan", tenantId], queryFn: () => api<PlanState>(`/api/tenants/${tenantId}/plan`), staleTime: 60_000 });
  const onPlans = useLocation().pathname === workspacePath(slug, "plans");
  const t = plan.data?.trial;
  if (!t || onPlans) return null;
  return (
    <div className={`trial-banner${t.ended ? " ended" : ""}`} role="status">
      <span>
        {t.ended ? <><strong>Your free trial has ended.</strong> Choose a plan to upload and convert more PDFs.</> : (
          <><strong>Free trial: {t.days_left} {t.days_left === 1 ? "day" : "days"} left.</strong> {t.pdfs_today} of {t.daily_pdfs} PDFs today.</>
        )}
      </span>
      <Link className="button primary" to={workspacePath(slug, "plans")}>{t.ended ? "Choose a plan" : "Upgrade"}</Link>
    </div>
  );
}
