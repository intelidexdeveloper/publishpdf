/* A workspace's own Google Analytics: the setup steps until it is connected, then what is
 * connected, whether Google knows the ID, and how to see it working. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { api, put } from "../api";
import { Button, SkeletonRows, Spinner } from "./Spinner";

// A GA4 web stream's Measurement ID: "G-" and exactly 10 letters or digits (the server checks the
// same, then asks Google whether the ID exists).
const GA4_ID = /^G-[A-Z0-9]{10}$/;

interface Settings { ga4_measurement_id: string | null; consent_banner_enabled: boolean }
/** google: does Google know the saved ID? "unknown": it couldn't be asked just now. */
interface Connection { google: "found" | "not_found" | "unknown" | null; live_reports: number }
interface Change { ga4_measurement_id: string | null; consent_banner_enabled: boolean; consent_banner_off_ack: string | null }

export default function GoogleAnalyticsCard({ tenantId, isAdmin, siteHost, siteUrl }: {
  tenantId: string; isAdmin: boolean; siteHost: string | null; siteUrl: string | null;
}) {
  const qc = useQueryClient();
  const settings = useQuery({ queryKey: ["settings", tenantId], queryFn: () => api<Settings>(`/api/tenants/${tenantId}/settings`) });
  const connection = useQuery({ queryKey: ["ga-connection", tenantId], queryFn: () => api<Connection>(`/api/tenants/${tenantId}/analytics/connection`) });
  const [editing, setEditing] = useState(false);
  const [done, setDone] = useState<string | null>(null);
  const card = useRef<HTMLElement>(null);
  const change = useMutation({
    mutationFn: (body: Change) => put(`/api/tenants/${tenantId}/analytics`, body),
    // (the button stays busy until the card shows the new state)
    onSuccess: () => Promise.all([qc.invalidateQueries({ queryKey: ["settings", tenantId] }), qc.invalidateQueries({ queryKey: ["ga-connection", tenantId] })]),
  });

  const saved = settings.data?.ga4_measurement_id ?? null;
  function save(body: Change) {
    const isNew = body.ga4_measurement_id !== saved;
    setDone(null);
    change.mutate(body, { onSuccess: () => {
      setEditing(false);
      setDone(!body.ga4_measurement_id ? "Google Analytics is disconnected. Your report pages no longer load it."
        : isNew ? "Google Analytics is connected." : "Changes saved.");
      card.current?.scrollIntoView({ block: "nearest", behavior: "smooth" });
    } });
  }
  function disconnect() {
    if (!confirm("Disconnect Google Analytics? New visits to your reports stop showing up there. Past visits stay in your Google Analytics account.")) return;
    save({ ga4_measurement_id: null, consent_banner_enabled: true, consent_banner_off_ack: null });
  }

  const google = connection.data?.google ?? null;
  const showForm = !saved || editing;
  return (
    <section className="card stack ga-card" ref={card}>
      <div className="card-head">
        <h2>Google Analytics</h2>
        {saved && (connection.isPending ? <Spinner label="Checking with Google" />
          : google === "not_found" ? <span className="badge bad">Not working</span>
          : <span className="badge ok">Connected</span>)}
        {settings.data && !saved && <span className="badge muted">Optional</span>}
      </div>
      {done && <p className="callout ok ga-done" role="status">{done}</p>}
      {settings.isPending && <SkeletonRows rows={3} />}
      {settings.isError && <p className="error">{settings.error.message}</p>}

      {settings.data && saved && !editing && (
        <>
          <Connected id={saved} banner={settings.data.consent_banner_enabled} c={connection.data} failed={connection.isError}
            checking={connection.isFetching} onCheck={() => connection.refetch()} siteUrl={siteUrl} />
          {isAdmin && (
            <div className="btn-row">
              <Button onClick={() => { change.reset(); setDone(null); setEditing(true); }}>Change ID or cookie banner</Button>
              <Button className="link danger" busy={change.isPending} busyLabel="Disconnecting" onClick={disconnect}>Disconnect</Button>
            </div>
          )}
          {change.isError && <p className="error" role="alert">{change.error.message}</p>}
        </>
      )}

      {settings.data && showForm && (
        <>
          {!saved && <Steps siteHost={siteHost} />}
          {isAdmin
            ? <ConnectForm key={saved ?? "new"} settings={settings.data} busy={change.isPending} serverError={change.isError ? change.error.message : null}
                onEdit={() => { if (change.isError) change.reset(); }} onSave={save} onCancel={saved ? () => { change.reset(); setEditing(false); } : undefined} />
            : <p className="muted small">An admin of this workspace can connect it.</p>}
        </>
      )}
    </section>
  );
}

function Connected({ id, banner, c, failed, checking, onCheck, siteUrl }: {
  id: string; banner: boolean; c: Connection | undefined; failed: boolean; checking: boolean; onCheck: () => void; siteUrl: string | null;
}) {
  const again = <Button className="link small" busy={checking} busyLabel="Checking with Google" onClick={onCheck}>Check again</Button>;
  const n = c?.live_reports ?? 0;
  return (
    <>
      <ul className="ga-checks">
        <Check state={!c ? "wait" : c.google === "found" ? "ok" : c.google === "not_found" ? "bad" : "wait"}>
          <strong><code>{id}</code></strong>
          <span>{failed ? <>We couldn't check this ID just now. {again}</>
            : !c ? "Checking with Google…"
            : c.google === "found" ? "Google recognises this Measurement ID."
            : c.google === "not_found" ? <>Google doesn't recognise this ID, so no visits are being counted there. Copy it again from GA4 Admin → Data streams. {again}</>
            : <>We couldn't reach Google to check this ID. It's saved and in use. {again}</>}</span>
        </Check>
        {c && (
          <Check state={n ? "ok" : "wait"}>
            <strong>{n ? "On your published reports" : "Waiting for your first published report"}</strong>
            <span>{n ? `Added to every page of your ${n === 1 ? "published report" : `${n} published reports`}, and to new ones as you publish them.`
              : "It's added to your report pages by itself when you publish."}</span>
          </Check>
        )}
        <Check state="ok">
          <strong>{banner ? "Cookie banner is on" : "Cookie banner is off"}</strong>
          <span>{banner ? "Only visitors who accept cookies are counted, so Google's numbers are usually lower than the ones above."
            : "Google Analytics loads for every visitor straight away."}</span>
        </Check>
      </ul>
      {n > 0 && c?.google !== "not_found" && (
        <div className="ga-try">
          <div>
            <strong>See it working</strong>
            <p className="small muted">Open your report site{banner && <> and choose <strong className="ink">Accept</strong> on the cookie banner</>}. Then
              in Google Analytics, open <strong className="ink">Reports → Realtime</strong>: your visit usually shows up within a minute or two. If it
              doesn't, check that the ID is from your own account and turn off any ad blocker.</p>
          </div>
          <div className="btn-row">
            {siteUrl && <a className="button secondary" href={siteUrl} target="_blank" rel="noreferrer">Open report site ↗</a>}
            <a className="button secondary" href="https://analytics.google.com/" target="_blank" rel="noreferrer">Open Google Analytics ↗</a>
          </div>
        </div>
      )}
    </>
  );
}

const MARK = { ok: "✓", bad: "!", wait: "·" } as const;
const MARK_LABEL = { ok: "Done", bad: "Problem", wait: "Waiting" } as const;
function Check({ state, children }: { state: keyof typeof MARK; children: ReactNode }) {
  return <li className={state}><span className="ga-mark" role="img" aria-label={MARK_LABEL[state]}>{MARK[state]}</span><div>{children}</div></li>;
}

function Steps({ siteHost }: { siteHost: string | null }) {
  return (
    <>
      <p className="small" style={{ margin: 0 }}>The counts above work without it. Connect it if your team already works in Google Analytics. We recommend
        a <strong>separate property just for your reports</strong>, so their visits don't mix with your main website's.</p>
      <ol className="analytics-steps small">
        <li>In <strong>your</strong> Google Analytics account, go to <strong>Admin → Create → Property</strong> and name it, for example, "Investor reports".</li>
        <li>Add a <strong>Web</strong> stream with your report site's address: <code>{siteHost ?? "ir.yourcompany.com"}</code>.</li>
        <li>Copy its <strong>Measurement ID</strong> (it starts with <code>G-</code>, not the Stream ID) and paste it below. There's no code to install.</li>
      </ol>
      <p className="muted small"><strong className="ink">Already using your main website's ID?</strong> That works too. To see only your reports in
        Google Analytics, filter by <strong>Hostname</strong> = <code>{siteHost ?? "your report site's address"}</code>.</p>
    </>
  );
}

function ConnectForm({ settings, busy, serverError, onEdit, onSave, onCancel }: {
  settings: Settings; busy: boolean; serverError: string | null; onEdit: () => void; onSave: (c: Change) => void; onCancel?: () => void;
}) {
  const saved = settings.ga4_measurement_id ?? "";
  const [gid, setGid] = useState(saved);
  const [banner, setBanner] = useState(settings.consent_banner_enabled);
  const [ack, setAck] = useState("");
  // The format is only complained about once the person has left the field.
  const [left, setLeft] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  useEffect(() => { if (serverError) input.current?.focus(); }, [serverError]);
  const valid = GA4_ID.test(gid);
  const formatError = left && !!gid && !valid
    ? /^GTM-/.test(gid) ? "That's a Google Tag Manager ID. Use the Measurement ID, which starts with G-."
      : /^\d+$/.test(gid) ? "That looks like the Stream ID. Use the Measurement ID next to it, which starts with G-."
      : "A Measurement ID is G- followed by 10 letters or digits. Copy it from GA4 Admin → Data streams."
    : null;
  const error = formatError ?? serverError;
  function submit(e: FormEvent) {
    e.preventDefault();
    setLeft(true);
    if (valid && !busy) onSave({ ga4_measurement_id: gid, consent_banner_enabled: banner, consent_banner_off_ack: banner ? null : ack });
  }
  return (
    <form className="ga-form" onSubmit={submit}>
      <label className="field"><span className="label">Your GA4 Measurement ID</span>
        <input ref={input} required value={gid} disabled={busy} autoComplete="off" spellCheck={false} placeholder="G-XXXXXXXXXX"
          onChange={(e) => { setGid(e.target.value.toUpperCase().trim()); onEdit(); }} onBlur={() => setLeft(true)}
          aria-invalid={!!error || undefined} aria-describedby={error ? "ga4-note" : undefined} />
        {error && <span className="error small" id="ga4-note" role="alert">{error}</span>}</label>
      <label className="check"><input type="checkbox" checked={banner} disabled={busy} onChange={(e) => setBanner(e.target.checked)} /> Show a cookie consent banner (analytics load only after a visitor accepts)</label>
      {!banner && (
        <label className="field"><span className="label">Why no banner? (recorded in the audit log)</span>
          <input required value={ack} disabled={busy} onChange={(e) => setAck(e.target.value)} placeholder="e.g. Legal confirmed another lawful basis for our markets" /></label>
      )}
      <div className="btn-row">
        <Button className="primary" busy={busy} busyLabel="Checking with Google">{onCancel ? "Save changes" : "Connect"}</Button>
        {onCancel && <Button type="button" disabled={busy} onClick={onCancel}>Cancel</Button>}
        {busy && <span className="muted small" aria-hidden>Checking the ID with Google…</span>}
      </div>
      <p className="muted small">The ID is added only to your published report pages, never to this dashboard, PublishPDF's website or anyone else's site.</p>
    </form>
  );
}
