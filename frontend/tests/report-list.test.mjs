// Finding a PDF or a draft in a long list, and sending a long list in parts. node --test; Vite compiles the TS.
import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { fileURLToPath } from "node:url";
import { createServer } from "vite";

const root = fileURLToPath(new URL("..", import.meta.url));
let vite, list, names;
before(async () => {
  vite = await createServer({ root, logLevel: "error", server: { middlewareMode: true, hmr: false }, appType: "custom" });
  list = await vite.ssrLoadModule("/src/reportList.ts");
  names = await vite.ssrLoadModule("/src/reportName.ts");
});
after(() => vite?.close());

const report = (company_name, live, latest) => ({
  company_name, period_label: "FY2026", report_type: "annual_report", live_version_id: live ? "live" : null,
  latest_version: latest && { status: latest, published_at: latest === "published" ? "2026-01-01" : null },
});
const live = report("ITC Limited", true, "published"), changed = report("Cipla", true, "needs_review");
const fresh = report("Dabur", false, "needs_review");

test("a draft is a newest version that isn't published, of a live report or a new one", () => {
  const shown = (key) => [live, changed, fresh].filter((r) => list.isShown(r, key)).map((r) => r.company_name);
  assert.deepEqual(shown("all"), ["ITC Limited", "Cipla", "Dabur"]);
  assert.deepEqual(shown("drafts"), ["Cipla", "Dabur"]);
  assert.deepEqual(shown("live"), ["ITC Limited", "Cipla"]);
  assert.equal(list.hasLiveDraft(fresh), false);
});

test("search finds every word typed, in any order and letter case", () => {
  const found = (typed) => list.searchReports([live, changed, fresh], typed, names.reportName).map((r) => r.company_name);
  assert.deepEqual(found("2026 itc"), ["ITC Limited"]);
  assert.deepEqual(found("  "), ["ITC Limited", "Cipla", "Dabur"]);
  assert.deepEqual(found("itc 2025"), []);
});

test("a long list is sent in parts, each report once", () => {
  const ids = Array.from({ length: 1000 }, (_, i) => i);
  const parts = list.inParts(ids, 10);
  assert.equal(parts.length, 100);
  assert.deepEqual(parts.flat(), ids);
  assert.deepEqual(list.inParts([], 10), []);
});
