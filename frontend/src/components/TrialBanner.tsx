import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { api, post } from "../api";
import { inr, type PlanState, utcDay } from "../pages/Credits";
import { workspacePath } from "../paths";
import { CardTrialDialog } from "./CardTrial";
import { Button } from "./Spinner";

/** A line over every workspace page while it is on the free trial: what is left of it, and the
 *  way to the plans. Nothing on a paid plan, nor on the Plans page (its heading shows the trial).
 *  While the trial still needs a card (backend/app/card_trial.py) it asks for one, and opens that
 *  dialog by itself once per browser session, so a new workspace is asked straight after signup. */
export default function TrialBanner({ tenantId, slug }: { tenantId: string; slug: string }) {
  const qc = useQueryClient();
  const plan = useQuery({ queryKey: ["plan", tenantId], queryFn: () => api<PlanState>(`/api/tenants/${tenantId}/plan`), staleTime: 60_000 });
  const onPlans = useLocation().pathname === workspacePath(slug, "plans");
  const t = plan.data?.trial;
  const card = t?.card;
  const askKey = `ppdf-card-asked-${tenantId}`;
  const [open, setOpen] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const autoOpen = !!card?.needed && !t?.ended;
  useEffect(() => {
    if (autoOpen && !sessionStorage.getItem(askKey)) { sessionStorage.setItem(askKey, "1"); setOpen(true); }
  }, [autoOpen, askKey]);
  if (!t || (onPlans && !card?.needed)) return null;

  async function cancel() {
    if (!window.confirm(`Cancel ${card!.plan_name}? You won't be charged, and your free trial still runs until ${utcDay(t!.ends_at)}.`)) return;
    setCancelling(true);
    try {
      const out = await post<{ plan_state: PlanState }>(`/api/tenants/${tenantId}/trial/card/cancel`);
      qc.setQueryData(["plan", tenantId], out.plan_state);
    } catch (e) { window.alert((e as Error).message); } finally { setCancelling(false); }
  }

  const dialog = open && card && <CardTrialDialog tenantId={tenantId} days={t.days} card={card} endsAt={t.ends_at} onClose={() => setOpen(false)} />;
  if (card?.needed && !t.ended) {
    return (
      <div className="trial-banner" role="status">
        <span><strong>Add a card to start your {t.days}-day free trial.</strong> No charge today: {card.plan_name} at {inr(card.amount_inr)}/month starts on {utcDay(t.ends_at)}, and you can cancel before then.</span>
        <Button className="primary" onClick={() => setOpen(true)}>Add card</Button>
        {dialog}
      </div>
    );
  }
  return (
    <div className={`trial-banner${t.ended ? " ended" : ""}`} role="status">
      <span>
        {t.ended ? <><strong>Your free trial has ended.</strong> Choose a plan to upload and convert more PDFs.</> : (
          <><strong>Free trial: {t.days_left} {t.days_left === 1 ? "day" : "days"} left.</strong> {t.pdfs_today} of {t.daily_pdfs} PDFs today.
            {card && card.charge_at && !card.cancelled && <> {card.plan_name} at {inr(card.amount_inr)}/month starts on {utcDay(card.charge_at)}.{" "}
              <button type="button" className="link" disabled={cancelling} onClick={cancel}>Cancel</button></>}
            {card?.cancelled && <> You cancelled, so nothing will be charged.</>}</>
        )}
      </span>
      <Link className="button primary" to={workspacePath(slug, "plans")}>{t.ended ? "Choose a plan" : "Upgrade"}</Link>
    </div>
  );
}
