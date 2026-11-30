import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { button, componentHarness, expand, loadComponents, mockBrowser, text, walk } from "./helpers/componentHarness.js";
import { maskAccountNumber } from "../src/utils/redaction.js";

const {
  App, LandingPage, ClearCheckPage, InstitutionalGateSelector,
  ClearCheckScopeNotice, ClearCheckReportNotice, ClearCheckFooterNotice,
  SCOPE_NOTICE, PRIVACY_NOTICE, REPORT_NOTICE, CHECK_ID_NOTICE, TERMS_NOTICE,
  API_BASE_URL,
} = await loadComponents(`
  export { default as LandingPage, InstitutionalGateSelector } from "./src/pages/LandingPage.jsx";
  export { default as ClearCheckPage } from "./src/pages/ClearCheckPage.jsx";
  export { default as ResultPanel } from "./src/components/ResultPanel.jsx";
  export * from "./src/components/ClearCheckDisclosures.jsx";
`);

const checkId = `chk_${"a".repeat(64)}`;
const preview = {
  check_id: checkId, findings_count: 1, jurisdiction: "US",
  jurisdiction_metadata: {}, notice: "Informational only.",
  redacted_summary: ["Past-due amount exceeds reported balance."], unlock_required: true,
};
const report = (count = 1) => ({
  ...preview, findings_count: count, unlocked: true,
  findings: count ? [{ code: "PAST_DUE_EXCEEDS_BALANCE", severity: "high", account_ref: "********5678", field: "reported_past_due", description: "Past-due amount exceeds reported balance." }] : [],
});
const response = (data, status = 200) => ({
  ok: status >= 200 && status < 300, status,
  headers: { get: () => "application/json" }, json: async () => data,
});
const view = (harness) => { harness.render(); return expand(harness.tree); };
const formIn = (tree) => walk(tree, (node) => node.type === "form");
const fieldIn = (tree, id) => walk(tree, (node) => node.type === "input" && node.props.id === id);
const page = (props = {}) => componentHarness(ClearCheckPage, { apiKey: "fixture-key", ...props });
async function submitPreview(harness) {
  const tree = view(harness);
  await formIn(tree).props.onSubmit({ preventDefault() {} });
  return view(harness);
}

function assertScope(value) {
  assert.ok(value.includes("Aspects Media Group LLC"));
  assert.ok(value.includes("legal advice"));
  assert.ok(value.includes("legal representation"));
  assert.ok(value.includes("financial or tax advice"));
  assert.ok(value.includes("credit-repair"));
  assert.match(value, /informational/i);
}

test("shared scope excludes professional advice and credit repair", () => {
  assertScope(text(ClearCheckScopeNotice({ privacy: true })));
  assert.ok(text(ClearCheckScopeNotice({ privacy: true })).includes(PRIVACY_NOTICE));
  assertScope(SCOPE_NOTICE);
});

test("report notice describes fixed account rules and does not turn no findings into permission", () => {
  const value = text(ClearCheckReportNotice());
  assertScope(value);
  assert.ok(value.includes(REPORT_NOTICE));
  assert.ok(value.includes(CHECK_ID_NOTICE));
  assert.match(value, /not confirmation that the data is complete or correct/);
  assert.match(value, /not a cryptographic signature/);
});

test("footer terms are readable, linkable, and describe the actual account workflow", () => {
  const tree = ClearCheckFooterNotice();
  assert.equal(tree.props.id, "clearcheck-terms");
  assert.equal(tree.props["aria-labelledby"], "clearcheck-terms-heading");
  assert.ok(text(tree).includes(TERMS_NOTICE));
  assert.ok(text(tree).includes("not constitute legal advice"));
  assert.ok(text(tree).includes("financial or tax advice"));
  assert.ok(text(tree).includes("Aspects Media Group LLC"));
  assert.ok(text(tree).includes("provides legal representation or credit-repair services"));
  assert.ok(text(tree).includes(PRIVACY_NOTICE));
});

test("hero describes entered accounts and places the disclosure before its primary CTA", () => {
  const harness = componentHarness(LandingPage, { onEnter() {}, apiKey: "fixture-key" });
  const tree = view(harness);
  const value = text(tree);
  assert.match(value, /Catch Inconsistent Account Dates, Balances, and Statuses/);
  assert.match(value, /Enter account dates, balances, and statuses/);
  assert.match(value, /SHA-256-derived Check ID/);
  assert.ok(value.indexOf(SCOPE_NOTICE) < value.indexOf("Run Free Consistency Preview"));
  assert.ok(button(tree, "Run Free Consistency Preview"));
  for (const claim of ["272 / 272", "100%", "Cryptographically signed audit receipt", "Certify borrower packets", "zero mathematical or statutory defects", "signed GATE: HOLD", "Before You Sign"]) assert.equal(value.includes(claim), false, claim);
  harness.unmount();
});

test("account example controls describe actual timeline, balance, and status comparisons", () => {
  const harness = componentHarness(InstitutionalGateSelector);
  let tree = view(harness);
  for (const [label, expected] of [["1. Timeline Checks", "future dates"], ["2. Balance Checks", "past-due amount larger"], ["3. Status Checks", "paid account with an outstanding balance"]]) {
    button(tree, label).props.onClick();
    tree = view(harness);
    assert.ok(text(tree).includes(expected));
  }
  harness.unmount();
});

test("input disclosure is above submit and includes honest identity transmission boundaries", () => {
  const harness = page();
  const tree = view(harness);
  const value = text(tree);
  assert.ok(value.indexOf(SCOPE_NOTICE) < value.indexOf("Run Free Consistency Preview →"));
  assert.ok(value.includes(PRIVACY_NOTICE));
  assert.match(value, /display formatting only/);
  assert.equal(walk(tree, (node) => node.type === "input" && node.props.type === "file"), null);
  harness.unmount();
});

test("actual ClearCheck handler still sends masked accounts and unchanged consumer fields to the existing preview method", async () => {
  const calls = [];
  globalThis.fetch = async (url, options) => { calls.push({ url, options }); return response(preview); };
  const harness = page();
  for (const [id, value] of [["consumer_name", "Sample Consumer"], ["consumer_email", "sample@example.test"], ["ssn_last4", "1234"], ["report_date", "2026-11-30"]]) {
    fieldIn(view(harness), id).props.onChange({ target: { value } });
  }
  const accountInput = walk(view(harness), (node) => node.type === "input" && node.props.maxLength === 64);
  accountInput.props.onChange({ target: { value: "123456785678" } });
  const tree = await submitPreview(harness);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, `${API_BASE_URL}/api/clearcheck/preview`);
  assert.equal(calls[0].options.method, "POST");
  const payload = JSON.parse(calls[0].options.body);
  assert.equal(payload.accounts[0].account_number, "********5678");
  assert.equal(calls[0].options.body.includes("123456785678"), false);
  assert.equal(payload.consumer_name, "Sample Consumer");
  assert.equal(payload.consumer_email, "sample@example.test");
  assert.equal(payload.ssn_last4, "1234");
  assert.equal(payload.report_date, "2026-11-30");
  assert.ok(text(tree).includes(PRIVACY_NOTICE) === false);
  assert.ok(text(tree).includes("SHA-256-derived Check ID:"));
  assertScope(text(tree));
  harness.unmount();
});

test("existing account masking preserves the expected long and short input behavior", () => {
  assert.equal(maskAccountNumber("12345678"), "****5678");
  assert.equal(maskAccountNumber("1234"), "****");
  assert.equal(maskAccountNumber("12"), "**");
  assert.equal(maskAccountNumber(""), "");
  assert.equal(maskAccountNumber("12 34 56 78"), "****5678");
});

test("preview contains the report limits and original backend summary", async () => {
  globalThis.fetch = async () => response(preview);
  const harness = page();
  const tree = await submitPreview(harness);
  assert.ok(text(tree).includes(REPORT_NOTICE));
  assert.ok(text(tree).includes(CHECK_ID_NOTICE));
  assert.ok(text(tree).includes(preview.redacted_summary[0]));
  assert.ok(text(tree).includes(checkId));
  assert.ok(button(tree, "View full report →"));
  harness.unmount();
});

for (const status of [402, 403]) {
  test(`report HTTP ${status} stays locked and preserves the existing single-report Stripe checkout action`, async () => {
    globalThis.window = mockBrowser("/");
    const calls = [];
    globalThis.fetch = async (url, options) => {
      calls.push({ url, options });
      if (url.endsWith("/preview")) return response(preview);
      if (url.includes("/report/")) return response({ detail: "Unlock required." }, status);
      return response({ checkout_url: "https://checkout.stripe.com/c/pay/fixture" });
    };
    const harness = page();
    button(await submitPreview(harness), "View full report →").props.onClick();
    await new Promise((done) => setImmediate(done));
    const tree = view(harness);
    assertScope(text(tree));
    assert.match(text(tree), /Report locked/);
    assert.equal(text(tree).includes("Configured Consistency Checks Passed"), false);
    await button(tree, "Unlock full report").props.onClick();
    assert.equal(calls.at(-1).url, `${API_BASE_URL}/api/clearcheck/checkout`);
    assert.deepEqual(JSON.parse(calls.at(-1).options.body), { check_id: checkId, customer_email: null });
    assert.equal(window.location.href, "https://checkout.stripe.com/c/pay/fixture");
    harness.unmount();
  });
}

for (const count of [0, 1]) {
  test(`unlocked report with ${count} findings uses scoped semantics, not signing or funding advice`, async () => {
    globalThis.fetch = async (url) => response(url.endsWith("/preview") ? preview : report(count));
    const harness = page();
    button(await submitPreview(harness), "View full report →").props.onClick();
    await new Promise((done) => setImmediate(done));
    const value = text(view(harness));
    assert.ok(value.includes(REPORT_NOTICE));
    assertScope(value);
    assert.match(value, count ? /HOLD — Account Discrepancies Flagged/ : /NO FINDINGS — Configured Consistency Checks Passed/);
    assert.equal(value.includes("CLEAN FILE"), false);
    assert.equal(value.includes("Safe to Sign"), false);
    assert.ok(value.includes("SHA-256-derived Check ID:"));
    harness.unmount();
  });
}

test("trial checkout still sends trial_7d and accepts only a Stripe checkout origin", async () => {
  globalThis.window = mockBrowser("/");
  let assigned;
  window.location.assign = (url) => { assigned = url; };
  const calls = [];
  globalThis.fetch = async (url, options) => {
    calls.push({ url, options });
    if (url.endsWith("/preview")) return response(preview);
    if (url.includes("/report/")) return response(report());
    return response({ url: "https://checkout.stripe.com/c/pay/trial-fixture" });
  };
  const harness = page();
  button(await submitPreview(harness), "View full report →").props.onClick();
  await new Promise((done) => setImmediate(done));
  const tree = view(harness);
  assert.ok(text(tree).indexOf(SCOPE_NOTICE) < text(tree).indexOf("Open 7-Day Access Checkout →"));
  await button(tree, "Open 7-Day Access Checkout →").props.onClick();
  assert.equal(calls.at(-1).url, "/api/clearcheck/checkout");
  assert.deepEqual(JSON.parse(calls.at(-1).options.body), { plan: "trial_7d" });
  assert.equal(assigned, "https://checkout.stripe.com/c/pay/trial-fixture");
  harness.unmount();
  globalThis.fetch = async (url) => response(url.endsWith("/preview") ? preview : url.includes("/report/") ? report() : { url: "https://example.test/not-stripe" });
  const rejectedHarness = page();
  button(await submitPreview(rejectedHarness), "View full report →").props.onClick();
  await new Promise((done) => setImmediate(done));
  assigned = undefined;
  await button(view(rejectedHarness), "Open 7-Day Access Checkout →").props.onClick();
  assert.equal(assigned, undefined);
  assert.match(text(view(rejectedHarness)), /valid Stripe checkout link was not returned/);
  rejectedHarness.unmount();
});

test("report network failure does not invent a cleared result and retains the disclosure", async () => {
  globalThis.fetch = async (url) => {
    if (url.endsWith("/preview")) return response(preview);
    throw new Error("offline");
  };
  const harness = page();
  button(await submitPreview(harness), "View full report →").props.onClick();
  await new Promise((done) => setImmediate(done));
  const value = text(view(harness));
  assert.match(value, /Report unavailable/);
  assertScope(value);
  assert.equal(value.includes("Configured Consistency Checks Passed"), false);
  harness.unmount();
});

test("App renders the footer notice across home, ClearCheck, and billing views", () => {
  for (const url of ["/", "/?tab=clearcheck", "/?tab=billing"]) {
    globalThis.window = mockBrowser(url);
    const harness = componentHarness(App);
    const tree = view(harness);
    const footer = walk(tree, (node) => node.type === "footer");
    assert.ok(text(footer).includes(TERMS_NOTICE));
    assert.equal(text(footer).includes("text-ink/35"), false);
    harness.unmount();
  }
});

test("metadata and modified consumer copy contain neither the forbidden adjective nor old signed-Check-ID claims", async () => {
  const files = ["index.html", "public/manifest.webmanifest", "src/App.jsx", "src/pages/LandingPage.jsx", "src/pages/ClearCheckPage.jsx", "src/components/ResultPanel.jsx", "src/components/ClearCheckDisclosures.jsx"];
  for (const file of files) {
    const source = await readFile(file, "utf8");
    assert.equal(source.toLowerCase().includes(["sov", "ereign"].join("")), false, file);
    assert.equal(source.includes("Cryptographically signed audit receipt"), false, file);
    assert.equal(source.includes("Only your SHA-256 verification digest"), false, file);
  }
  const html = await readFile("index.html", "utf8");
  assert.match(html, /ClearCheck™ \| Account Timeline, Balance &amp; Status Checks/);
  assert.match(html, /Aspects Media Group LLC/);
});
