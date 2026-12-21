import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState, type FormEvent } from "react";
import { api, put, useTenantRole } from "../api";
import { useMe } from "../App";
import { Button, SkeletonRows, Spinner } from "../components/Spinner";
import { useTenantId } from "../workspace";

const GA4_ID = /^G-[A-Z0-9]{10}$/;

interface Stats {
  days: number;
  totals: { visitors: number; views: number; crawler_visits: number };
  /** The first day visitors were counted (earlier visits count only as views); null: none yet. */
  visitors_since: string | null;
  reports: { report_id: string; label: string; visitors: number; views: number; crawlers: Record<string, number> }[];
  daily: { day: string; visitors: number; views: number; crawler_visits: number }[];
}

const fmtDay = (iso: string) => new Date(iso + "T00:00:00").toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });

export default function Analytics() {
  const tenantId = useTenantId();
  const me = useMe().data;
  const { isAdmin } = useTenantRole(me, tenantId);
  const qc = useQueryClient();
  const settings = useQuery({ queryKey: ["settings", tenantId], queryFn: () => api<{ ga4_measurement_id: string | null; consent_banner_enabled: boolean }>(`/api/tenants/${tenantId}/settings`) });
  const [days, setDays] = useState(30);
  const stats = useQuery({ queryKey: ["stats", tenantId, days], queryFn: () => api<Stats>(`/api/tenants/${tenantId}/analytics/stats?days=${days}`) });
  // (the same query as the home page's: the report site's address, for the setup steps)
  const domain = useQuery({
    queryKey: ["domain", tenantId],
    queryFn: () => api<{ domain: { hostname: string; status: string } | null; site_origin: string; custom_domain_live: boolean }>(`/api/tenants/${tenantId}/domain`),
  });
  const siteHost = (() => { try { return domain.data ? new URL(domain.data.site_origin).host : null; } catch { return null; } })();
  const [gid, setGid] = useState("");
  const [banner, setBanner] = useState(true);
  const [ack, setAck] = useState("");
  const [msg, setMsg] = useState<string | null>(null);
  useEffect(() => { if (settings.data) { setGid(settings.data.ga4_measurement_id ?? ""); setBanner(settings.data.consent_banner_enabled); } }, [settings.data]);
  const save = useMutation({
    mutationFn: () => put(`/api/tenants/${tenantId}/analytics`, { ga4_measurement_id: gid || null, consent_banner_enabled: banner, consent_banner_off_ack: banner ? null : ack }),
    onSuccess: () => { setMsg("Saved. Your published pages use this from the next visit."); qc.invalidateQueries({ queryKey: ["settings", tenantId] }); },
    onError: (e: Error) => setMsg(e.message),
  });
  // A GA4 web stream's Measurement ID: "G-" and exactly 10 letters or digits (the server checks the same).
  const gidBad = !!gid.trim() && !GA4_ID.test(gid.trim());
  function submit(e: FormEvent) { e.preventDefault(); if (!gidBad) save.mutate(); }

  const periodStart = new Date(Date.now() - days * 86400000).toISOString().slice(0, 10);
  const visitorsLate = !!stats.data?.visitors_since && stats.data.visitors_since > periodStart;
  const maxDay = Math.max(1, ...(stats.data?.daily.map((d) => d.views + d.crawler_visits) ?? [1]));
  const crawlers = new Map<string, number>();
  stats.data?.reports.forEach((r) => Object.entries(r.crawlers).forEach(([k, n]) => crawlers.set(k, (crawlers.get(k) ?? 0) + n)));

  return (
    <>
      <h1>Analytics</h1>
      <p className="muted analytics-intro">
        Track who reads <strong className="ink">your published report site</strong>: the pages your investors and readers visit.
        This is your own tracking, for your site only. It has nothing to do with PublishPDF's
        website or this dashboard.
      </p>
      <form className="card stack" onSubmit={submit}>
        <h2>Connect your Google Analytics</h2>
        <p className="small" style={{ margin: 0 }}>We recommend a <strong>separate Google Analytics property just for your reports</strong>, so
          their visits don't mix with your main website's.</p>
        <ol className="analytics-steps small">
          <li>In <strong>your</strong> Google Analytics account, go to <strong>Admin → Create → Property</strong> and name it, for example, "Investor reports".</li>
          <li>Add a <strong>Web</strong> stream with your report site's address: <code>{siteHost ?? "ir.yourcompany.com"}</code>.</li>
          <li>Copy its <strong>Measurement ID</strong> (it starts with <code>G-</code>), paste it below and save. Visits show up in that
            property from the next visit on.</li>
        </ol>
        <p className="muted small"><strong className="ink">Already using your main website's ID?</strong> That works too, but your reports'
          visits are mixed in with the rest of your site. To see only your reports in Google Analytics, filter by <strong>Hostname</strong> = <code>{siteHost ?? "your report site's address"}</code>.</p>
        <p className="muted small">Your ID is added only to your published report pages, never to this dashboard, PublishPDF's website or
          anyone else's site. Without an ID, the visit counts below still work.</p>
        <label className="field"><span className="label">Your GA4 Measurement ID</span><input value={gid} disabled={!isAdmin} onChange={(e) => setGid(e.target.value.toUpperCase().trim())} placeholder="G-XXXXXXXXXX"
          aria-invalid={gidBad || undefined} aria-describedby="ga4-note" />
          {gidBad && <span className="error small" id="ga4-note" role="alert">A Measurement ID is G- followed by 10 letters or digits, like G-AB12CD34EF. Copy it from GA4 Admin → Data streams.</span>}</label>
        <label className="check"><input type="checkbox" checked={banner} disabled={!isAdmin} onChange={(e) => setBanner(e.target.checked)} /> Show a cookie consent banner (analytics load only after a visitor accepts)</label>
        {!banner && (
          <label className="field"><span className="label">Why no banner? (recorded in the audit log)</span>
            <input required value={ack} onChange={(e) => setAck(e.target.value)} placeholder="e.g. Legal confirmed another lawful basis for our markets" /></label>
        )}
        {isAdmin && <div><Button className="primary" busy={save.isPending} busyLabel="Saving" disabled={gidBad}>Save</Button></div>}
        {msg && <p className="small" role="status">{msg}</p>}
      </form>

      <div className="card">
        <div className="toolbar">
          <h2>Visits to your report site</h2>
          <select value={days} onChange={(e) => setDays(Number(e.target.value))} aria-label="Period"><option value={7}>Last 7 days</option><option value={30}>Last 30 days</option><option value={90}>Last 90 days</option></select>
          {stats.isFetching && !stats.isPending && <Spinner label="Updating" />}
        </div>
        {stats.isPending && <SkeletonRows label="Loading visits" />}
        {stats.isError && <p className="error">{stats.error.message}</p>}
        <p className="muted small" style={{ margin: "0 0 10px" }}>Counted by PublishPDF's servers as pages of your published reports are served:
          no cookies and no Google Analytics needed. Your GA reports may differ, since they count only visitors who accept cookies.</p>
        <p className="muted small" style={{ margin: "0 0 10px" }}><strong className="ink">Visitors</strong> are different people, each counted once a day
          (someone who comes back on another day counts again). <strong className="ink">Page views</strong> count every time a page is opened, reloads included.
          {visitorsLate && <> Visitors are counted from {fmtDay(stats.data!.visitors_since!)}; earlier visits show only as page views.</>}</p>
        {stats.data && stats.data.daily.length === 0 && <p className="muted">No visits yet. Publish a report and share its link.</p>}
        {stats.data && stats.data.daily.length > 0 && (
          <>
            <div className="stat-row" style={{ marginBottom: 12 }}>
              <div className="stat"><span className="stat-n">{stats.data.totals.visitors.toLocaleString()}</span><span className="stat-l">visitors</span></div>
              <div className="stat"><span className="stat-n">{stats.data.totals.views.toLocaleString()}</span><span className="stat-l">page views</span></div>
              <div className="stat"><span className="stat-n muted">{stats.data.totals.crawler_visits.toLocaleString()}</span><span className="stat-l">AI and search crawler visits</span></div>
            </div>
            <div className="bars" role="img" aria-label="Daily visits: people and crawlers">
              {stats.data.daily.map((d) => (
                <div key={d.day} className="bar" title={`${d.day}: ${d.visitors} visitors, ${d.views} page views, ${d.crawler_visits} crawler visits`}>
                  <span className="b-bot" style={{ height: `${(d.crawler_visits / maxDay) * 100}%` }} />
                  <span className="b-human" style={{ height: `${(d.views / maxDay) * 100}%` }} />
                </div>
              ))}
            </div>
            <p className="legend small"><i className="b-human" /> page views by people <i className="b-bot" /> AI and search crawlers</p>
            <h3>By report</h3>
            <table>
              <thead><tr><th scope="col">Report</th><th scope="col">Visitors</th><th scope="col">Page views</th><th scope="col">Crawler visits</th></tr></thead>
              <tbody>
                {stats.data.reports.map((r) => (
                  <tr key={r.report_id}><td>{r.label}</td><td>{r.visitors}</td><td>{r.views}</td>
                    <td className="small">{Object.entries(r.crawlers).sort((a, b) => b[1] - a[1]).map(([k, n]) => `${k} ${n}`).join(" · ") || "–"}</td></tr>
                ))}
              </tbody>
            </table>
            <h3>By crawler</h3>
            <table>
              <thead><tr><th scope="col">Crawler</th><th scope="col">Visits</th></tr></thead>
              <tbody>{[...crawlers.entries()].sort((a, b) => b[1] - a[1]).map(([k, n]) => <tr key={k}><td>{k}</td><td>{n}</td></tr>)}</tbody>
            </table>
          </>
        )}
      </div>
    </>
  );
}
