/* A plan's two allowances: PDF pages and AI credits.
 *
 * Pages: every PDF uploaded counts the pages it has, one for one (backend/app/page_meter.py).
 * AI credits: what the AI work on it really used (backend/app/ai_usage.py).
 * A plan or a top-up is kept as its credits, and comes with the pages those credits typically cover,
 * measured on 23 real 30-page PDFs (a median of 34 credits). The backend uses the same rate
 * (backend/app/plans.py: CREDITS_PER_PAGE). */

export const CREDITS_PER_PAGE = 10 / 9;

/** The pages a plan or top-up of this many credits comes with: to the nearest 5 from 100 up, to a
 *  whole page below that. */
export function pagesFor(credits: number): number {
  const p = credits / CREDITS_PER_PAGE;
  if (p >= 100) return Math.round(p / 5) * 5;
  return Math.max(credits > 0 ? 1 : 0, Math.round(p));
}

/** "1 page", "1,800 pages". */
export const pagesN = (n: number) => `${n.toLocaleString("en-US")} page${n === 1 ? "" : "s"}`;
/** "1 AI credit", "2,000 AI credits". */
export const creditsN = (n: number) => `${n.toLocaleString("en-US")} AI credit${n === 1 ? "" : "s"}`;
