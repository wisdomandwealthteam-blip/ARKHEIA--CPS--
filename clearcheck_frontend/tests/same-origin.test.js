import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import vm from "node:vm";
import { tabFromLocation, tabUrl } from "../src/utils/navigation.js";
import { loadComponents } from "./helpers/componentHarness.js";

const { api, API_BASE_URL } = await loadComponents();

test("all central API requests stay on the current origin", async () => {
  assert.equal(API_BASE_URL, "");
  const before = globalThis.fetch;
  const urls = [];
  globalThis.fetch = async (url) => {
    urls.push(url);
    return { ok: true, headers: { get: () => "application/json" }, json: async () => ({}) };
  };
  try {
    await api.health();
    await api.clearCheckPreview({}, "test-key");
    await api.clearCheckReport("chk_has/slash", "test-key");
    await api.clearCheckCheckout("chk_local", null, "test-key");
    await api.governanceCheck({}, "test-key");
    assert.deepEqual(urls, ["/health", "/api/clearcheck/preview", "/api/clearcheck/report/chk_has%2Fslash", "/api/clearcheck/checkout", "/api/governance/check"]);
    assert.ok(urls.every((url) => url.startsWith("/") && !url.startsWith("//")));
  } finally {
    globalThis.fetch = before;
  }
});

test("trial, report, and billing clients contain no cross-origin backend URLs", async () => {
  for (const path of ["src/App.jsx", "src/pages/ClearCheckPage.jsx", "src/utils/apiClient.js", "src/utils/billingApi.js"]) {
    const source = await readFile(path, "utf8");
    assert.doesNotMatch(source, /https:\/\/arkheia-cps-\d+\.onrender\.com/);
    assert.doesNotMatch(source, /VITE_API_BASE_URL/);
  }
});

test("direct ClearCheck page and Stripe return queries preserve intended selection", () => {
  for (const path of ["/clearcheck", "/clearcheck/", "/?tab=clearcheck", "/?check_id=chk_local&checkout=success"]) {
    assert.equal(tabFromLocation(new URL(path, "https://current-origin.test")), "clearcheck");
  }
  assert.equal(tabFromLocation(new URL("/clearcheck?trial=active", "https://current-origin.test")), "billing");
  assert.equal(tabUrl(new URL("/", "https://current-origin.test"), "clearcheck"), "/clearcheck");
});

test("service worker never intercepts live API, billing, docs, or credential query traffic", async () => {
  const listeners = {};
  vm.runInNewContext(await readFile("public/sw.js", "utf8"), {
    URL, Set,
    self: { location: { origin: "https://current-origin.test" }, addEventListener: (name, callback) => { listeners[name] = callback; } },
  });
  for (const path of ["/api/clearcheck/report/chk_test", "/api/stripe/webhook", "/risk/auto", "/health", "/billing/status", "/v1/public-keys", "/docs", "/openapi.json", "/?session_id=cs_test", "/assets/app.js?token=x", "/missing-path"]) {
    let intercepted = false;
    listeners.fetch({ request: { method: "GET", url: `https://current-origin.test${path}`, mode: "navigate" }, respondWith: () => { intercepted = true; } });
    assert.equal(intercepted, false, path);
  }
});
