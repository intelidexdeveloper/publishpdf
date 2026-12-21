import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useLayoutEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { api, put, useTenantRole } from "../api";
import { useMe } from "../App";
import { Button, SkeletonRows, Spinner } from "../components/Spinner";
import { ReportLink, useTenantId } from "../workspace";

const GA4_ID = /^G-[A-Z0-9]{10}$/;

interface Stats {
  days: number;
  totals: { visitors: number; views: number; crawler_visits: number };
  /** The first day visitors were counted (earlier visits count only as views); null: none yet. */
  visitors_since: string | null;
  reports: { report_id: string; label: string; visitors: number; views: number; crawlers: Record<string, number> }[];
  daily: { day: string; visitors: number; views: number; crawler_visits: number }[];
}
type Day = Stats["daily"][number];
type Metric = "visitors" | "views" | "crawler_visits";

const METRICS: { key: Metric; label: string }[] = [
  { key: "visitors", label: "Visitors" },
  { key: "views", label: "Page views" },
  { key: "crawler_visits", label: "AI & search crawlers" },
];
const PERIODS = [7, 30, 90];

// (UTC days, as the server counts them)
const parse = (s: string) => new Date(s + "T00:00:00Z");
const shortDay = (s: string) => parse(s).toLocaleDateString("en-GB", { day: "numeric", month: "short", timeZone: "UTC" });
const longDay = (s: string) => parse(s).toLocaleDateString("en-GB", { weekday: "short", day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
const num = (n: number) => n.toLocaleString();

/** Every day of the period (the server lists only days with visits), oldest first. */
function allDays(days: number, daily: Day[]): Day[] {
  const by = new Map(daily.map((d) => [d.day, d]));
  const today = new Date();
  const out: Day[] = [];
  for (let i = days; i >= 0; i--) {
    const day = new Date(Date.UTC(today.getUTCFullYear(), today.getUTCMonth(), today.getUTCDate() - i)).toISOString().slice(0, 10);
    out.push(by.get(day) ?? { day, visitors: 0, views: 0, crawler_visits: 0 });
  }
  return out;
}

/** "Nice" axis maximum and step for 4 intervals (whole numbers: these are counts). */
function axis(max: number): { top: number; step: number } {
  if (max <= 4) return { top: 4, step: 1 };
  const raw = max / 4;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((k) => k * mag).find((s) => s >= raw && Number.isInteger(s)) ?? 10 * mag;
  return { top: step * 4, step };
}

// Who a crawler works for, so a company can tell AI assistants from search engines (app.public.BOTS).
const AI_BOTS = new Set(["GPTBot", "OAI-SearchBot", "ChatGPT-User", "ClaudeBot", "Claude-User", "Claude-SearchBot", "anthropic-ai",
  "PerplexityBot", "Perplexity-User", "Google-Extended", "CCBot", "Bytespider", "Amazonbot", "Meta", "DuckAssistBot", "Cohere",
  "MistralAI-User", "YouBot"]);
const SEARCH_BOTS = new Set(["Googlebot", "Bingbot", "Applebot", "DuckDuckBot", "YandexBot", "Baiduspider"]);
const botKind = (name: string) => (AI_BOTS.has(name) ? "AI" : SEARCH_BOTS.has(name) ? "Search" : null);

export default function Analytics() {
  const tenantId = useTenantId();
  const me = useMe().data;
  const { isAdmin } = useTenantRole(me, tenantId);
  const qc = useQueryClient();
  const settings = useQuery({ queryKey: ["settings", tenantId], queryFn: () => api<{ ga4_measurement_id: string | null; consent_banner_enabled: boolean }>(`/api/tenants/${tenantId}/settings`) });
  const [days, setDays] = useState(30);
  const stats = useQuery({
    queryKey: ["stats", tenantId, days],
    queryFn: () => api<Stats>(`/api/tenants/${tenantId}/analytics/stats?days=${days}`),
    placeholderData: keepPreviousData,     // a new period keeps the last one on screen while it loads
  });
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

  return (
    <>
      <h1>Analytics</h1>
      <p className="muted analytics-intro">
        Who reads <strong className="ink">your published report site</strong>{siteHost && <> (<code>{siteHost}</code>)</>}: people, and the
        AI and search crawlers that read your reports. Counted by PublishPDF as pages are served, with no cookies.
      </p>

      <section className="card visits">
        <div className="card-head">
          <h2>Visits to your report site</h2>
          <div className="visits-tools">
            {stats.isFetching && !stats.isPending && <Spinner label="Updating" />}
            <div className="seg-soft" role="group" aria-label="Period">
              {PERIODS.map((p) => (
                <button type="button" key={p} className={p === days ? "on" : ""} aria-pressed={p === days} onClick={() => setDays(p)}>{p} days</button>
              ))}
            </div>
          </div>
        </div>
        {stats.isPending && <SkeletonRows label="Loading visits" />}
        {stats.isError && <p className="error">{stats.error.message}</p>}
        {stats.data && <Visits s={stats.data} days={stats.data.days} stale={stats.isPlaceholderData} tenantId={tenantId ?? ""} />}
      </section>

      <form className="card stack" onSubmit={submit}>
        <h2>Connect your Google Analytics</h2>
        <p className="small" style={{ margin: 0 }}>Optional: the counts above work without it. We recommend a <strong>separate Google Analytics
          property just for your reports</strong>, so their visits don't mix with your main website's.</p>
        <ol className="analytics-steps small">
          <li>In <strong>your</strong> Google Analytics account, go to <strong>Admin → Create → Property</strong> and name it, for example, "Investor reports".</li>
          <li>Add a <strong>Web</strong> stream with your report site's address: <code>{siteHost ?? "ir.yourcompany.com"}</code>.</li>
          <li>Copy its <strong>Measurement ID</strong> (it starts with <code>G-</code>), paste it below and save. Visits show up in that
            property from the next visit on.</li>
        </ol>
        <p className="muted small"><strong className="ink">Already using your main website's ID?</strong> That works too, but your reports'
          visits are mixed in with the rest of your site. To see only your reports in Google Analytics, filter by <strong>Hostname</strong> = <code>{siteHost ?? "your report site's address"}</code>.</p>
        <p className="muted small">Your ID is added only to your published report pages, never to this dashboard, PublishPDF's website or
          anyone else's site. Google Analytics counts only visitors who accept cookies, so its numbers are usually lower than the ones above.</p>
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
    </>
  );
}

function Visits({ s, days, stale, tenantId }: { s: Stats; days: number; stale: boolean; tenantId: string }) {
  const [metric, setMetric] = useState<Metric>("visitors");
  const series = useMemo(() => allDays(days, s.daily), [days, s.daily]);
  const from = series[0].day;
  const visitorsLate = !!s.visitors_since && s.visitors_since > from;
  const crawlers = useMemo(() => {
    const m = new Map<string, number>();
    s.reports.forEach((r) => Object.entries(r.crawlers).forEach(([k, n]) => m.set(k, (m.get(k) ?? 0) + n)));
    return [...m.entries()].sort((a, b) => b[1] - a[1]);
  }, [s.reports]);
  const read = s.reports.filter((r) => r.views > 0 || r.visitors > 0);
  const name = METRICS.find((m) => m.key === metric)!;

  if (s.daily.length === 0) {
    return (
      <div className="visits-empty">
        <p><strong className="ink">No visits in the last {days} days.</strong></p>
        <p className="muted small">Publish a report and share its link: visits from people and AI crawlers show up here within a minute.</p>
      </div>
    );
  }
  return (
    <div className={stale ? "is-stale" : undefined}>
      <div className="metric-tiles three" role="tablist" aria-label="What the chart shows">
        {METRICS.map((m) => (
          <button type="button" role="tab" key={m.key} aria-selected={m.key === metric} className={m.key === metric ? "on" : ""} onClick={() => setMetric(m.key)}>
            <span className="small">{m.label}</span>
            <span className="tile-n">{num(s.totals[m.key])}</span>
          </button>
        ))}
      </div>
      <div className="chart-head">
        <span className="muted small">{name.label} per day · {shortDay(from)} – {shortDay(series[series.length - 1].day)}</span>
        {metric === "visitors" && visitorsLate && <span className="muted small">Counted from {shortDay(s.visitors_since!)}</span>}
      </div>
      <VisitChart series={series} metric={metric} visitorsSince={s.visitors_since} />

      <div className="visits-grid">
        <div>
          <h3>Reports</h3>
          {read.length === 0 ? <p className="muted small">No visits from people yet, only crawlers.</p> : (
            <ReportRows rows={read} tenantId={tenantId} />
          )}
        </div>
        <div>
          <h3>AI & search crawlers</h3>
          {crawlers.length === 0 ? <p className="muted small">No crawler visits in this period.</p> : (
            <ul className="share-list">
              {crawlers.map(([k, n]) => {
                const kind = botKind(k);
                return (
                  <li key={k}>
                    <span className="sl-label">{k === "Other" ? "Other bots and tools" : k}{kind && <span className="bot-kind">{kind}</span>}</span>
                    <span className="sl-n">{num(n)}</span>
                    <span className="sl-bar crawler" aria-hidden><span style={{ width: `${(n / crawlers[0][1]) * 100}%` }} /></span>
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      </div>
      <p className="muted small visits-note">
        <strong className="ink">Visitors</strong> are different people, each counted once a day: someone who comes back another day counts again.{" "}
        <strong className="ink">Page views</strong> count every time a page is opened, reloads included.
        {visitorsLate && <> Visitors are counted from {shortDay(s.visitors_since!)}; earlier visits show only as page views.</>}
      </p>
    </div>
  );
}

function ReportRows({ rows, tenantId }: { rows: Stats["reports"]; tenantId: string }) {
  const top = Math.max(1, ...rows.map((r) => r.views));
  return (
    <table className="report-visits">
      <thead><tr><th scope="col">Report</th><th scope="col" className="num">Visitors</th><th scope="col" className="num">Page views</th></tr></thead>
      <tbody>
        {rows.map((r) => (
          <tr key={r.report_id}>
            <td>
              <span className="rv-name">{r.report_id === "site" ? "Home and other pages" : <ReportLink tenantId={tenantId} reportId={r.report_id}>{r.label}</ReportLink>}</span>
              <span className="sl-bar" aria-hidden><span style={{ width: `${(r.views / top) * 100}%` }} /></span>
            </td>
            <td className="num">{num(r.visitors)}</td>
            <td className="num">{num(r.views)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function VisitChart({ series, metric, visitorsSince }: { series: Day[]; metric: Metric; visitorsSince: string | null }) {
  const wrap = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(640);
  const [hover, setHover] = useState<number | null>(null);
  useLayoutEffect(() => {
    const el = wrap.current;
    if (!el) return;
    const ro = new ResizeObserver(([e]) => setWidth(Math.max(240, Math.floor(e.contentRect.width))));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  const height = width < 480 ? 170 : 220;
  const pad = { l: 34, r: 4, t: 10, b: 24 };
  const plotW = width - pad.l - pad.r;
  const plotH = height - pad.t - pad.b;
  const n = series.length;
  const { top, step } = axis(Math.max(0, ...series.map((d) => d[metric])));
  const band = plotW / n;
  const barW = Math.max(2, Math.min(20, band * 0.62));
  const y = (v: number) => pad.t + plotH - (v / top) * plotH;
  const every = Math.max(1, Math.ceil(n / Math.max(2, Math.floor(plotW / 64))));
  const notCounted = (d: Day) => !visitorsSince || d.day < visitorsSince;
  const hovered = hover === null ? null : series[hover];
  const label = METRICS.find((m) => m.key === metric)!;
  // Days before visitors were counted: shaded, so an empty stretch isn't read as nobody visiting.
  const firstCounted = series.findIndex((d) => !notCounted(d));
  const uncounted = metric !== "visitors" ? 0 : firstCounted === -1 ? n : firstCounted;
  return (
    <div className="day-bars visit-chart" ref={wrap} onMouseLeave={() => setHover(null)}>
      <svg width={width} height={height} role="img" aria-label={`${label.label} per day, ${shortDay(series[0].day)} to ${shortDay(series[n - 1].day)}`}>
        {Array.from({ length: 5 }, (_, i) => (
          <g key={i}>
            <line x1={pad.l} x2={width - pad.r} y1={y(step * i)} y2={y(step * i)} className={i === 0 ? "axis" : "grid"} />
            <text x={pad.l - 8} y={y(step * i) + 4} textAnchor="end" className="tick">{num(step * i)}</text>
          </g>
        ))}
        {uncounted > 0 && (
          <g className="vc-uncounted">
            <rect x={pad.l} y={pad.t} width={uncounted * band} height={plotH} rx={4} />
            {uncounted * band > 110 && <text x={pad.l + (uncounted * band) / 2} y={pad.t + plotH / 2} textAnchor="middle" className="tick">Not counted yet</text>}
          </g>
        )}
        {series.map((d, i) => {
          const v = d[metric];
          const x = pad.l + i * band + (band - barW) / 2;
          const top = y(v);
          const r = Math.min(4, barW / 2, y(0) - top);
          return (
            <g key={d.day} opacity={hover === null || hover === i ? 1 : 0.4}>
              {v > 0 && (
                // rounded at the data end, square at the baseline
                <path className={`vc-bar${metric === "crawler_visits" ? " crawler" : ""}`}
                  d={`M${x},${y(0)} V${top + r} Q${x},${top} ${x + r},${top} H${x + barW - r} Q${x + barW},${top} ${x + barW},${top + r} V${y(0)} Z`} />
              )}
              <rect x={pad.l + i * band} y={pad.t} width={band} height={plotH + pad.b} fill="transparent"
                onMouseEnter={() => setHover(i)} onClick={() => setHover(hover === i ? null : i)} />
              {i % every === 0 && <text x={pad.l + i * band + band / 2} y={height - 6} textAnchor="middle" className="tick">{shortDay(d.day)}</text>}
            </g>
          );
        })}
      </svg>
      {hovered && hover !== null && (
        <div className="chart-tip" style={{ left: Math.min(Math.max(pad.l + hover * band + band / 2, 115), width - 115) }} role="status">
          <div className="tip-day">{longDay(hovered.day)}</div>
          {METRICS.map((m) => (
            <div className={`tip-row${m.key === metric ? " on" : ""}`} key={m.key}>
              <i className={m.key === "crawler_visits" ? "crawler" : ""} />
              <span className="tip-label">{m.label}</span>
              <span>{m.key === "visitors" && notCounted(hovered) ? "not counted yet" : num(hovered[m.key])}</span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
