// A finished report whose refresh failed (a 502 while the server is busy) keeps asking until the
// server answers, so "Lost touch with the server… Retrying" goes away by itself.
import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { fileURLToPath } from "node:url";
import { createServer } from "vite";

const root = fileURLToPath(new URL("..", import.meta.url));
let vite, polling, ApiError, failureText, QueryClient, QueryObserver;
before(async () => {
  globalThis.window ??= globalThis;      // React Query only polls in a browser
  vite = await createServer({ root, logLevel: "error", server: { middlewareMode: true, hmr: false }, appType: "custom" });
  polling = await vite.ssrLoadModule("/src/polling.ts");
  ({ ApiError, failureText } = await vite.ssrLoadModule("/src/api.ts"));
  ({ QueryClient, QueryObserver } = await import("@tanstack/react-query"));
});
after(() => vite?.close());

const q = (data, error = null) => ({ state: { data, error } });

test("polls while busy, stops when done, and starts again after losing the server", () => {
  const every = polling.pollWhile((d) => d?.status === "processing", 3000);
  assert.equal(every(q({ status: "processing" })), 3000);
  assert.equal(every(q({ status: "needs_review" })), false);
  assert.equal(every(q({ status: "needs_review" }, new ApiError(502, "x"))), polling.RETRY_LOST_MS);
  assert.equal(every(q({ status: "needs_review" }, new TypeError("Failed to fetch"))), polling.RETRY_LOST_MS);
});

test("an answer of no (signed out, not found) is final", () => {
  for (const status of [401, 403, 404]) assert.equal(polling.lostTouch(new ApiError(status, "x")), false);
  assert.equal(polling.lostTouch(null), false);
});

test("a finished report recovers by itself once the server is back", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout", "setInterval"] });
  const flush = async () => { for (let i = 0; i < 20; i++) await Promise.resolve(); };
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  let down = false, calls = 0;
  const obs = new QueryObserver(client, {
    queryKey: ["version", "v"], refetchIntervalInBackground: true,
    queryFn: async () => { calls++; if (down) throw new ApiError(502, "Bad gateway"); return { status: "needs_review" }; },
    refetchInterval: polling.pollWhile((d) => d?.status === "processing", 3000),
  });
  const stop = obs.subscribe(() => {});
  const go = async (ms) => { for (let n = 0; n < ms; n += 500) { t.mock.timers.tick(500); await flush(); } };
  await go(1000);
  assert.equal(calls, 1);
  await go(20000);
  assert.equal(calls, 1, "a finished report isn't polled");
  down = true;
  obs.refetch(); await go(1000);
  assert.equal(obs.getCurrentResult().isError, true);
  down = false;
  await go(6000);
  assert.equal(obs.getCurrentResult().isError, false, "the banner is gone");
  const n = calls; await go(20000);
  assert.equal(calls, n, "and polling has stopped again");
  stop(); client.clear();
});

test("a busy server is named as such, and the server's own words always win", () => {
  assert.match(failureText(502, {}, "Something went wrong."), /server is busy/);
  assert.equal(failureText(503, { detail: "The database is away." }, "x"), "The database is away.");
  assert.equal(failureText(500, {}, "Something went wrong."), "Something went wrong.");
});
