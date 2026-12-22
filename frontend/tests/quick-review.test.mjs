// "Mark all as right" on the flagged items: one click decides what nobody has decided yet.
import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { fileURLToPath } from "node:url";
import { createServer } from "vite";

const root = fileURLToPath(new URL("..", import.meta.url));
let vite, markRest;
before(async () => {
  vite = await createServer({ root, logLevel: "error", server: { middlewareMode: true, hmr: false }, appType: "custom" });
  ({ markRest } = await vite.ssrLoadModule("/src/pages/report/QuickReview.tsx"));
});
after(() => vite?.close());

test("marks every undecided item right and keeps the choices already made", () => {
  const before = { b: { action: "edit", value: "12.5" }, c: { action: "skip" }, d: { action: "not_a_figure" }, e: { action: "undecided" } };
  const got = markRest(before, ["a", "b", "c", "d", "e"]);
  assert.deepEqual(got, { a: { action: "confirm" }, b: { action: "edit", value: "12.5" }, c: { action: "skip" },
    d: { action: "not_a_figure" }, e: { action: "confirm" } });
  assert.deepEqual(before.e, { action: "undecided" });
});
