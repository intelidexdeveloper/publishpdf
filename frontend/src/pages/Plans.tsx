import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api, useTenantRole } from "../api";
import { useMe } from "../App";
import { BillingPage, BuyCreditsDialog, CreditMeter, type CreditsState, Row, Section, Stat } from "../components/BillingUi";
import { IconCalendar, IconDocument, IconUpload } from "../components/Icons";
import { SkeletonRows } from "../components/Spinner";
import { creditsN, pagesFor, pagesN } from "../allowance";
import { ChangePlanCard, inr, type PlanState, type TrialState, utcDay } from "./Credits";
import { useTenantId } from "../workspace";

/** Plans: the plans to move to (paid through Razorpay), with the free trial in a box beside the
 *  heading and in detail under the plans, and credit top-ups. */
export default function Plans() {
  const tenantId = useTenantId()!;
  const me = useMe().data;
  const { isAdmin } = useTenantRole(me, tenantId);
  const base = `/api/tenants/${tenantId}`;
  const plan = useQuery({ queryKey: ["plan", tenantId], queryFn: () => api<PlanState>(`${base}/plan`) });
  const credits = useQuery({ queryKey: ["credits", tenantId], queryFn: () => api<CreditsState>(`${base}/credits`), enabled: isAdmin });
  const [buying, setBuying] = useState(false);
  const data = plan.data;

  return (
    <BillingPage title="Plans" intro="Choose the plan that fits how many PDFs you publish"
      aside={data?.trial && <TrialBox trial={data.trial} />}>
      {plan.isError ? <p className="error">{plan.error.message}</p> : !data ? <SkeletonRows rows={3} label="Loading plans" /> : (
        <>
          <ChangePlanCard tenantId={tenantId} data={data} isAdmin={isAdmin} />
          {data.trial && !data.trial.ended && <TrialSection plan={data} trial={data.trial} />}
          <Section title="Top-ups">
            {!isAdmin ? <p className="muted small bp-pad">Ask an admin of this workspace to top up.</p>
              : !credits.data ? <SkeletonRows rows={1} label="Loading top-ups" /> : credits.data.packs.length === 0 ? (
                <p className="muted small bp-pad">Top-ups aren't on sale yet.</p>
              ) : (
                <Row label={<strong>Need more this month?</strong>}
                  detail={`${credits.data.packs.map((p) => `${pagesN(pagesFor(p.credits))} + ${creditsN(p.credits)} for ${inr(p.price_inr)}`).join(" · ")}. They don't expire.`}
                  action={<button type="button" className="secondary pill" onClick={() => setBuying(true)}>Top up</button>} />
              )}
          </Section>
          <p className="muted small plans-foot">
            Prices are in rupees and paid a month at a time. Only a plan started with the card you saved for the free trial renews by itself, until you cancel it. All nine figure checks
            are free on every plan. <a href="/pricing" target="_blank" rel="noreferrer">See the pricing page</a>.
          </p>
        </>
      )}
      {buying && credits.data && <BuyCreditsDialog tenantId={tenantId} credits={credits.data} onClose={() => setBuying(false)} />}
    </BillingPage>
  );
}

/** The trial in a box beside the page's heading: what is left of it, or that it has ended. */
function TrialBox({ trial }: { trial: TrialState }) {
  return (
    <div className={`trial-box${trial.ended ? " ended" : ""}`} role="status">
      {trial.ended ? (
        <>
          <strong>Your free trial ended on {utcDay(trial.ends_at)}.</strong>
          <span>Choose a plan below to upload and convert more PDFs. Pages you already published stay online.</span>
        </>
      ) : (
        <>
          <strong>Free trial: {trial.days_left} {trial.days_left === 1 ? "day" : "days"} left</strong>
          <span>{trial.pdfs_today} of {trial.daily_pdfs} PDFs today</span>
        </>
      )}
    </div>
  );
}

/** What is left of the trial, in detail, under the plans. */
function TrialSection({ plan, trial }: { plan: PlanState; trial: TrialState }) {
  return (
    <div className="bp-stats four trial-stats" aria-label="Your free trial">
      <Stat icon={<IconCalendar size={17} />} label="Free trial" value={`${trial.days_left} ${trial.days_left === 1 ? "day" : "days"} left`}
        sub={`The trial ends on ${utcDay(trial.ends_at)}.`} />
      <Stat icon={<IconUpload size={17} />} label="PDFs today" value={`${trial.pdfs_today} of ${trial.daily_pdfs}`} unit="used"
        sub={trial.next_upload_at ? `You can upload again after ${new Date(trial.next_upload_at).toLocaleString()}.` : "Counted over the last 24 hours."} />
      <Stat icon={<IconDocument size={17} />} label="Pages per PDF" value={`First ${trial.pages}`}
        sub="Later pages are shown blurred. Any plan converts every page." />
      <CreditMeter plan={plan} />
    </div>
  );
}
