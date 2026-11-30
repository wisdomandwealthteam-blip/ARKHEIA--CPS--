import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import postcss from "postcss";
import tailwindcss from "tailwindcss";
import theme from "../tailwind.config.js";
import { button, componentHarness, expand, loadComponents, mockBrowser, text, walk } from "./helpers/componentHarness.js";

const { App, ClearCheckPage, LandingPage, RiskTierBadge, SubscriptionStatusBadge } = await loadComponents(`
  export { default as ClearCheckPage } from "./src/pages/ClearCheckPage.jsx";
  export { default as LandingPage } from "./src/pages/LandingPage.jsx";
  export { default as RiskTierBadge } from "./src/components/RiskTierBadge.jsx";
  export { default as SubscriptionStatusBadge } from "./src/components/SubscriptionStatusBadge.jsx";
`);
const css = await readFile("src/index.css", "utf8");
const compiled = (await postcss([tailwindcss(theme)]).process(css, { from: "src/index.css" })).root;
const rule = (selector) => {
  let found;
  compiled.walkRules(selector, (node) => { found = node; });
  assert.ok(found, `Missing compiled style: ${selector}`);
  return Object.fromEntries(found.nodes.filter((node) => node.type === "decl").map((node) => [node.prop, node.value]));
};
const response = (data, status = 200) => ({
  ok: status >= 200 && status < 300, status,
  headers: { get: () => "application/json" }, json: async () => data,
});
const checkId = `chk_${"a".repeat(64)}`;
const preview = {
  check_id: checkId, findings_count: 3, jurisdiction: "US", jurisdiction_metadata: {},
  notice: "Informational only.", redacted_summary: ["Configured account-data findings."], unlock_required: true,
};
const fullReport = (count = 3) => ({
  ...preview, unlocked: true, findings_count: count,
  findings: ["low", "medium", "high"].slice(0, count).map((severity) => ({
    code: `FINDING_${severity.toUpperCase()}`, severity, account_ref: "****5678",
    field: "reported_balance", description: `${severity} finding from configured account-data checks.`,
  })),
});
const view = (harness) => { harness.render(); return expand(harness.tree); };

// Compile Tailwind in memory: this validates component styles without producing a deployment build.
test("design tokens and compiled semantic pills use the exact requested palette", () => {
  const colors = theme.theme.extend.colors;
  assert.equal(colors.paper, "#F8FAFC");
  assert.equal(colors.ink, "#0F172A");
  assert.equal(colors.signal, "#1E3A8A");
  assert.equal(colors["signal-hover"], "#1D4ED8");
  for (const [style, token, expected] of [
    ["pass", "low", ["#059669", "#ECFDF5", "#A7F3D0"]],
    ["hold", "moderate", ["#B45309", "#FFFBEB", "#FDE68A"]],
    ["high", "high", ["#B91C1C", "#FEF2F2", "#FECACA"]],
  ]) {
    assert.deepEqual([colors.risk[token], colors.risk[`${token}-bg`], colors.risk[`${token}-border`]], expected);
    const declarations = rule(`.cc-pill-${style}`);
    for (const [property, hex] of [["color", expected[0]], ["background-color", expected[1]], ["border-color", expected[2]]]) {
      const rgb = hex.slice(1).match(/../g).map((value) => parseInt(value, 16)).join(" ");
      assert.ok(declarations[property].startsWith(`rgb(${rgb} /`), `${style} ${property}`);
    }
  }
  assert.ok(rule(".cc-button-primary")["background-color"].startsWith("rgb(30 58 138 /"));
  assert.ok(rule(".cc-button-primary:hover:not(:disabled)")["background-color"].startsWith("rgb(29 78 216 /"));
  assert.ok(rule(".cc-card")["background-color"].startsWith("rgb(255 255 255 /"));
});

test("typography, elevation, control sizing, focus, and reduced motion are intentional", () => {
  assert.ok(theme.theme.extend.fontFamily.display.includes("sans-serif"));
  assert.ok(theme.theme.extend.boxShadow.card);
  assert.match(css, /font-variant-numeric: tabular-nums/);
  assert.equal(rule(".cc-control")["min-height"], "3rem");
  assert.equal(rule(".focus-ring:focus-visible").outline, "3px solid #1D4ED8");
  assert.match(css, /prefers-reduced-motion: reduce/);
});

test("ClearCheck is the primary shell identity and the hero preserves its disclosure before the CTA", () => {
  globalThis.window = mockBrowser("/");
  const app = componentHarness(App);
  const shell = app.render();
  const header = walk(shell, (node) => node.type === "header");
  assert.match(header.props.className, /bg-ink/);
  assert.ok(button(header, "ClearCheck™"));
  assert.ok(button(header, "Overview"));
  assert.ok(button(header, "GovernanceCheck"));
  app.unmount();
  const landing = componentHarness(LandingPage, { onEnter() {}, apiKey: "fixture-key" });
  const tree = view(landing);
  const hero = walk(tree, (node) => node.type === "section" && node.props.className.includes("cc-hero"));
  assert.match(hero.props.className, /bg-ink/);
  assert.ok(text(hero).indexOf("Aspects Media Group LLC") < text(hero).indexOf("Run Free Consistency Preview"));
  assert.match(button(hero, "Run Free Consistency Preview").props.className, /cc-button-primary/);
  landing.unmount();
});

test("consumer and account forms have tablet/desktop two-column grids and consistent controls", () => {
  const harness = componentHarness(ClearCheckPage, { apiKey: "fixture-key" });
  const tree = view(harness);
  const consumerGrid = walk(tree, (node) => node.type === "div" && node.props.className?.includes("sm:grid-cols-2") && walk(node, (child) => child.props?.id === "consumer_name"));
  const accountGrid = walk(tree, (node) => node.type === "div" && node.props.className?.includes("sm:grid-cols-2") && walk(node, (child) => child.props?.maxLength === 64));
  assert.ok(consumerGrid);
  assert.ok(accountGrid);
  for (const id of ["consumer_name", "consumer_email", "ssn_last4", "report_date", "jurisdiction"]) {
    assert.match(walk(tree, (node) => node.type === "input" && node.props.id === id).props.className, /cc-control/);
  }
  assert.match(button(tree, "Run Free Consistency Preview →").props.className, /cc-button-primary/);
  harness.unmount();
});

test("three step labels and active state follow the existing input, preview, and full report transitions", async () => {
  globalThis.fetch = async (url) => response(url.endsWith("/preview") ? preview : fullReport());
  const harness = componentHarness(ClearCheckPage, { apiKey: "fixture-key" });
  let tree = view(harness);
  const active = () => walk(tree, (node) => node.props?.["aria-current"] === "step");
  for (const label of ["1. Enter Report Data", "2. Free Preview", "3. Full Report"]) {
    assert.ok(walk(tree, (node) => node.type === "button" && node.props["aria-label"] === label));
  }
  assert.equal(active().props["aria-label"], "1. Enter Report Data");
  await walk(tree, (node) => node.type === "form").props.onSubmit({ preventDefault() {} });
  tree = view(harness);
  assert.equal(active().props["aria-label"], "2. Free Preview");
  button(tree, "View full report →").props.onClick();
  await new Promise((done) => setImmediate(done));
  tree = view(harness);
  assert.equal(active().props["aria-label"], "3. Full Report");
  const unlocked = walk(tree, (node) => node.type === "span" && text(node) === "● UNLOCKED");
  assert.match(unlocked.props.className, /cc-pill-pass/);
  const hold = walk(tree, (node) => node.type === "span" && text(node) === "HOLD — Account Discrepancies Flagged");
  assert.match(hold.props.className, /cc-pill-hold/);
  for (const [severity, style] of [["low", "pass"], ["medium", "hold"], ["high", "high"]]) {
    const badge = walk(tree, (node) => node.type === "span" && text(node) === severity);
    assert.match(badge.props.className, new RegExp(`cc-pill-${style}`));
  }
  harness.unmount();
});

test("zero findings remains a scoped pass while billing and risk badges retain their status values", async () => {
  globalThis.fetch = async (url) => response(url.endsWith("/preview") ? preview : fullReport(0));
  const harness = componentHarness(ClearCheckPage, { apiKey: "fixture-key" });
  let tree = view(harness);
  await walk(tree, (node) => node.type === "form").props.onSubmit({ preventDefault() {} });
  button(view(harness), "View full report →").props.onClick();
  await new Promise((done) => setImmediate(done));
  tree = view(harness);
  assert.match(walk(tree, (node) => node.type === "span" && text(node) === "NO FINDINGS — Configured Consistency Checks Passed").props.className, /cc-pill-pass/);
  assert.match(text(tree), /not confirmation that the data is complete or correct/);
  harness.unmount();
  assert.match(RiskTierBadge({ tier: "HIGH" }).props.className, /cc-pill-high/);
  assert.equal(text(RiskTierBadge({ tier: "HIGH" })), "HIGH");
  for (const tier of ["PASS", "UNLOCKED"]) assert.match(RiskTierBadge({ tier }).props.className, /cc-pill-pass/);
  for (const tier of ["HOLD", "MEDIUM"]) assert.match(RiskTierBadge({ tier }).props.className, /cc-pill-hold/);
  assert.match(SubscriptionStatusBadge({ status: "active" }).props.className, /cc-pill-pass/);
  assert.equal(text(SubscriptionStatusBadge({ status: "past_due" })), "past due");
});
