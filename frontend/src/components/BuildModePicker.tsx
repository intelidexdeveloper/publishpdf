import { useEffect } from "react";
import { IconCheck, IconSparkle } from "./Icons";

export type BuildMode = "layout" | "full";

export interface BuildOption {
  mode: BuildMode;
  max_credits: number;
  max_usd: number;
  parts: { layout: number; labels: number; check: number };
  available: boolean;
  unavailable_reason: string | null;
  labels_available: boolean;
}

export interface BuildOptions {
  default: BuildMode;
  options: BuildOption[];
  allowance: { limit: number | null; used: number; remaining: number | null; balance?: number; available?: number | null } | null;
  credit_usd: number;
  /** The extractive "overview" landing page, offered only for long reports. */
  landing?: { available: boolean; min_pages: number };
  /** How many of the nine checks can run on one figure of this PDF (null: not known). */
  checks?: { total: number; max_per_figure: number; scanned: "none" | "some" | "all" } | null;
  /** How the page looks (backend/app/editions.py): a rebuilt web page, or every page as printed. */
  editions?: { default: "web" | "exact"; options: { key: "web" | "exact"; title: string; description: string }[] };
}

/** The figure-checks claim, true for every figure of this PDF: the second PDF parser needs a
 *  text layer, so a scanned PDF gets at most 8 of the 9 checks. */
function checksText(c: BuildOptions["checks"]): string {
  if (!c) return "Up to 9 checks run on each figure, where they apply (8 on scanned pages)";
  if (c.scanned === "all") return `Up to ${c.max_per_figure} checks run on each figure (a scanned PDF has no text layer for the second PDF parser)`;
  if (c.scanned === "some") return `Up to ${c.max_per_figure} checks run on each figure, where they apply (${c.max_per_figure - 1} on this PDF's scanned pages)`;
  return `Up to ${c.max_per_figure} checks run on each figure, where they apply`;
}

/** Opt-in extractive "overview" landing page for long reports. No AI, no credits: a second
 *  page composed entirely of content already in the report. Shown only when it's available. */
export function LandingOption({ data, value, onChange }: {
  data: BuildOptions; value: boolean; onChange: (v: boolean) => void;
}) {
  if (!data.landing?.available) return null;
  return (
    <fieldset className="build-picker landing-picker">
      <legend>A short overview page?</legend>
      <label className={`landing-option${value ? " on" : ""}`}>
        <input type="checkbox" checked={value} onChange={(e) => onChange(e.target.checked)} />
        <span className="lo-body">
          <span className="lo-title">Add an overview page</span>
          <span className="bo-summary">A short landing page that pulls this report's own highlights, key figures and
            contents onto one page, linking into the full report. It is free: no AI, and every word and number is copied
            unchanged from the report.</span>
          <span className="bo-best">Best for: long reports ({data.landing.min_pages}+ pages). The full report keeps its own address.</span>
        </span>
      </label>
    </fieldset>
  );
}

export const BUILD_MODE_LABEL: Record<BuildMode, string> = {
  layout: "AI builds the layout",
  full: "Use AI to build the page",
};

const SUMMARY: Record<BuildMode, string> = {
  layout: "AI designs every page as a real web page. You review any figures the checks flag.",
  full: "AI designs every page as a real web page, and helps check the figures.",
};

function points(o: BuildOption, checks: BuildOptions["checks"]): string[] {
  if (o.mode === "layout") return ["Every page rebuilt as a web page: headings, cards, stat tiles, galleries", "AI never writes words or numbers; it only arranges them",
    `${checksText(checks)}. Anything they flag waits for you to review`];
  return ["Every page rebuilt as a web page: headings, cards, stat tiles, galleries",
    "AI never writes words or numbers; it only arranges them",
    "AI double-checks flagged figures first, so fewer are left for you",
    ...(o.labels_available ? ["AI names sections our rules can't"] : [])];
}

const BEST: Record<BuildMode, string> = {
  layout: "Most PDFs: a clean, readable web page",
  full: "Long or scanned PDFs, and reports full of figures: least for you to review",
};

const creditsText = (n: number) => `${n.toLocaleString()} AI credit${n === 1 ? "" : "s"}`;

/** The ways to build a PDF's page and what each does, the recommended one first. What the AI work
 *  uses is counted in AI credits, and said once (the upload's last step), not on every option. */
export default function BuildModePicker({ data, value, onChange, current, usage }: {
  data: BuildOptions; value: BuildMode; onChange: (m: BuildMode) => void; current?: BuildMode | null;
  /** About how many AI credits this PDF will really use (backend/app/estimates.py). */
  usage?: { low: number; high: number } | null;
}) {
  const a = data.allowance;
  // One way to build a page is offered: the recommended one (full AI), or, where the plan doesn't
  // allow it on a PDF this long, AI layout, so the PDF can still be built.
  const one = data.options.find((o) => o.mode === data.default && o.available)
    ?? data.options.find((o) => o.mode === "full" && o.available) ?? data.options.find((o) => o.available) ?? data.options[0];
  const options = one ? [one] : [];
  // (the one offered is the one built: a rebuild of a page once built otherwise follows it)
  useEffect(() => { if (one && value !== one.mode) onChange(one.mode); }, [one, value, onChange]);
  const chosen = data.options.find((o) => o.mode === value);
  // What AI may still spend: the month's allowance left plus any bought top-ups.
  const left = a ? (a.available ?? a.remaining) : null;
  const short = !!chosen && left !== null && (usage ? usage.high : chosen.max_credits) > left;
  return (
    <fieldset className="build-picker">
      <legend>How we build it</legend>
      <div className="build-options" role="radiogroup">
        {options.map((o) => {
          const on = value === o.mode;
          const rec = o.mode === data.default;
          return (
            <label key={o.mode} className={`build-option${on ? " on" : ""}${rec ? " rec" : ""}${o.available ? "" : " disabled"}`}>

              <input type="radio" name="build_mode" value={o.mode} checked={on} disabled={!o.available} onChange={() => onChange(o.mode)} />
              <span className="bo-head">
                <span className="bo-radio" aria-hidden />
                <span className="bo-title big">{BUILD_MODE_LABEL[o.mode]}</span>
                {current === o.mode && <span className="badge">Current</span>}
                <span className="bo-spark" aria-hidden><IconSparkle size={16} /></span>
              </span>
              <span className="bo-summary">{SUMMARY[o.mode]}</span>
              <ul className="bo-points">
                {points(o, data.checks).map((p) => <li key={p}><IconCheck size={14} />{p}</li>)}
              </ul>
              <span className="bo-best">Best for: {BEST[o.mode]}</span>
              {!o.available && <span className="error small">{o.unavailable_reason}</span>}
            </label>
          );
        })}
      </div>
      <p className="bo-note">
        The AI work is counted in AI credits, and you're charged only for what your PDF really needs.
        {a && a.limit !== null && ` You have ${creditsText(a.remaining!)} of ${a.limit.toLocaleString()} left${a.balance ? `, plus ${a.balance.toLocaleString()} you added` : ""}.`}
      </p>
      {short && (
        <p className="callout warn small" style={{ marginTop: 8 }}>
          This could need more than the {creditsText(left!)} you have left. AI stops when they run out: the rest of the page
          is built without AI, and nothing fails.
        </p>
      )}
    </fieldset>
  );
}
