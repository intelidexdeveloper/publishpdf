import type { Report } from "./api";

/** Which of the workspace's PDFs a list shows. "drafts": the newest version isn't published yet. */
export type Show = "all" | "drafts" | "live";
export const SHOWS: readonly { key: Show; label: string }[] = [
  { key: "all", label: "All" }, { key: "drafts", label: "Drafts" }, { key: "live", label: "Live" },
];

type Listed = Pick<Report, "live_version_id" | "latest_version">;

/** Something is waiting to be published: a new report, or changes to a live one. */
export const hasDraft = (r: Listed): boolean => !!r.latest_version && !r.latest_version.published_at;

/** Changes to a page that is already live, waiting to be published. */
export const hasLiveDraft = (r: Listed): boolean => !!r.live_version_id && hasDraft(r);

export const isShown = (r: Listed, show: Show): boolean =>
  show === "drafts" ? hasDraft(r) : show === "live" ? !!r.live_version_id : true;

/** The reports whose name has every word typed, in any order and letter case ("itc 2026"). */
export function searchReports<T>(list: readonly T[], typed: string, nameOf: (r: T) => string): T[] {
  const words = typed.toLowerCase().split(/\s+/).filter(Boolean);
  return words.length ? list.filter((r) => { const n = nameOf(r).toLowerCase(); return words.every((w) => n.includes(w)); }) : [...list];
}

/** `list` in parts of at most `size` (a long list is sent to the server part by part). */
export const inParts = <T,>(list: readonly T[], size: number): T[][] =>
  Array.from({ length: Math.ceil(list.length / size) }, (_, i) => list.slice(i * size, (i + 1) * size));

/** Where a draft stands, in a few words, with its badge's colour. */
export function draftState(r: Listed): { label: string; tone: "warn" | "ok" | "bad" } {
  const s = r.latest_version?.status;
  return s === "processing" ? { label: "Updating the page", tone: "warn" }
    : s === "failed" ? { label: "Couldn't be built", tone: "bad" }
    : s === "validation_issues" ? { label: "Has figures to resolve", tone: "bad" }
    : { label: "Ready to review", tone: "ok" };
}
