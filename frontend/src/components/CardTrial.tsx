/* The card at signup (backend/app/card_trial.py): a workspace on the free trial saves a card or UPI
 * mandate before its first upload. Razorpay's checkout opens for a subscription whose first charge
 * is the trial's end, so nothing is charged today; cancelling before then charges nothing. */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, post, type ApiError } from "../api";
import { checkoutLoadError, CHECKOUT_DID_NOT_LOAD, failureReason, loadCheckout, type RazorpayFailure } from "../checkout";
import { inr, type PlanState, utcDay } from "../pages/Credits";
import { Modal } from "./BillingUi";
import { IconCheckCircle, IconShield } from "./Icons";
import { Button } from "./Spinner";

export interface TrialCard {
  needed: boolean; plan: string; plan_name: string; amount_inr: number;
  status: string | null; charge_at: string | null; cancelled: boolean;
}
interface CardStart { key_id: string; subscription_id: string; name: string; description: string; prefill: Record<string, string>; charge_at: string }
interface CardSuccess { razorpay_payment_id: string; razorpay_subscription_id: string; razorpay_signature: string }

/** The server's answer when an upload waits for the trial's card. */
export const isCardNeeded = (e: unknown): e is ApiError => !!e && typeof e === "object" && (e as ApiError).field === "card";

export function CardTrialDialog({ tenantId, days, card, endsAt, onClose }: {
  tenantId: string; days: number; card: TrialCard; endsAt: string; onClose: () => void;
}) {
  const qc = useQueryClient();
  const base = `/api/tenants/${tenantId}`;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);

  async function addCard() {
    setBusy(true); setError(null);
    try {
      const sub = await post<CardStart>(`${base}/trial/card`);
      try { await loadCheckout(); } catch (e) { throw new Error(checkoutLoadError((e as Error).message) ? CHECKOUT_DID_NOT_LOAD : (e as Error).message); }
      const accent = getComputedStyle(document.documentElement).getPropertyValue("--accent").trim();
      const rzp = new window.Razorpay!({
        key: sub.key_id, subscription_id: sub.subscription_id, name: sub.name, description: sub.description,
        prefill: sub.prefill, notes: { product: "publishpdf" }, ...(accent ? { theme: { color: accent } } : {}),
        handler: (r: CardSuccess) => {
          post<{ plan_state: PlanState }>(`${base}/trial/card/verify`, r)
            .then((out) => { qc.setQueryData(["plan", tenantId], out.plan_state); setDone(true); })
            .catch((e: Error) => setError(e.message)).finally(() => setBusy(false));
        },
        modal: { ondismiss: () => setBusy(false) },
      });
      rzp.on("payment.failed", (r: RazorpayFailure) => setError(failureReason(r) || "Razorpay couldn't save this card. Try another card or UPI."));
      rzp.open();
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  }

  const charge = utcDay(endsAt);
  return (
    <Modal title={done ? "Your free trial has started" : `Start your ${days}-day free trial`} onClose={onClose}>
      {done ? (
        <>
          <p><IconCheckCircle size={18} /> Your card is saved. Upload your first PDF now.</p>
          <p className="muted small">{card.plan_name} at {inr(card.amount_inr)}/month starts on {charge}. Cancel any time before then from Billing and you pay nothing.</p>
          <Button className="primary lg" onClick={onClose}>Start uploading</Button>
        </>
      ) : (
        <>
          <ul className="card-trial-points">
            <li><strong>You won't be charged today.</strong> The trial is free for {days} days.</li>
            <li>On <strong>{charge}</strong> your {card.plan_name} plan starts at <strong>{inr(card.amount_inr)}/month</strong>.</li>
            <li>Cancel before then and you pay nothing.</li>
          </ul>
          <p className="muted small"><IconShield size={14} /> Razorpay saves your card or UPI. Your bank may show a small check amount, which is refunded.</p>
          {error && <p className="error" role="alert">{error}</p>}
          <Button className="primary lg" busy={busy} busyLabel="Opening Razorpay" onClick={addCard}>Add card and start trial</Button>
        </>
      )}
    </Modal>
  );
}

/** The dialog for a refusal that waits for the card (an upload on a trial with no card yet). */
export function CardTrialAsk({ tenantId, onClose }: { tenantId: string; onClose: () => void }) {
  const plan = useQuery({ queryKey: ["plan", tenantId], queryFn: () => api<PlanState>(`/api/tenants/${tenantId}/plan`) });
  const t = plan.data?.trial;
  if (!t?.card) return null;
  return <CardTrialDialog tenantId={tenantId} days={t.days} card={t.card} endsAt={t.ends_at} onClose={onClose} />;
}
