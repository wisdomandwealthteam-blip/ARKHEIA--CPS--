// Consumer landing copy describes the implemented account-data workflow.
import { useState } from "react";
import ClearCheckPage from "./ClearCheckPage";
import { ClearCheckScopeNotice, CHECK_ID_NOTICE } from "../components/ClearCheckDisclosures";

const PILOT_MAILTO =
  "mailto:admin@aspectsmediagroup.com?subject=ARKHEIA%20DVE%20Pilot%20Request";

const CONTRACT_STAGES = ["Enter Report Data", "Free Preview", "Full Report"];

function scrollToClearCheck() {
  const el = document.getElementById("clearcheck-module");
  if (!el) return;
  el.scrollIntoView({ behavior: "smooth", block: "start" });
  setTimeout(() => {
    el.querySelector("input, select, textarea, button")?.focus({ preventScroll: true });
  }, 600);
}

const pilotMailto = (product) =>
  `mailto:admin@aspectsmediagroup.com?subject=${encodeURIComponent(product)}%20Pilot`;

const BADGE_STYLES = {
  "ACCOUNT CHECKS": "cc-pill-pass",
  "API MODULE": "border-blue-200 bg-blue-50 text-signal",
  "REFERENCE MODULE": "cc-pill-hold",
};

const GATE_MODES = [
  {
    label: "1. Timeline Checks",
    context: "Compare entered account opening, closing, and activity dates with the report date. The implemented rules flag inconsistent date ordering and future dates.",
    output: "Output: timeline findings from the dates you submit.",
  },
  {
    label: "2. Balance Checks",
    context: "Compare reported balances, past-due amounts, and an optional credit limit. For example, a past-due amount larger than the reported balance is flagged.",
    output: "Output: balance-consistency findings, not payment or APR recalculation.",
  },
  {
    label: "3. Status Checks",
    context: "Compare account status with the dates and balances supplied. A paid account with an outstanding balance or an open account with a closing date can produce a finding.",
    output: "Output: account-status findings, not legal clearance or credit-repair advice.",
  },
];

const VALUE_CARDS = [
  {
    title: "Account Numbers Masked Before Submission",
    body: "Your browser masks account numbers before the preview request. For longer numbers, the final four characters remain visible. This feature does not redact your entire identity or a document.",
  },
  {
    title: "Fixed Rules for Dates, Balances & Statuses",
    body: "Enter account dates, balances, and statuses. ClearCheck compares those values using the implemented timeline, balance, and status-consistency rules; it does not generate a legal opinion.",
  },
  {
    title: "A SHA-256-Derived Check ID",
    body: "Each submission receives a content-derived Check ID and a finding summary. Unlock access to view the full rule findings. The ID is a hash-based identifier, not a cryptographic signature.",
  },
];

export default function LandingPage({ onEnter, apiKey, trialSessionId }) {
  const products = [
    {
      name: "ClearCheck™",
      useCase: "Account timeline, balance, and status consistency checks over the values you enter.",
      badge: "ACCOUNT CHECKS",
      body: "Enter account data, preview the finding count and summary, then unlock full findings. Account numbers are masked before submission; other entered consumer and account details are sent to the service.",
      action: { label: "Run ClearCheck →", onClick: scrollToClearCheck },
    },
    {
      name: "RiskCheck™",
      useCase: "Auto and housing risk evaluators for structured inputs.",
      badge: "API MODULE",
      body: "The existing Auto and Housing forms submit their fields to the corresponding risk endpoints and display the returned score and factors. A score is informational, not approval to transact.",
      action: { label: "Open RiskCheck evaluator →", onClick: () => onEnter("auto") },
    },
    {
      name: "SettlementCheck™",
      useCase: "Declared split-total and gross-amount consistency checks.",
      badge: "REFERENCE MODULE",
      body: "Compare the declared split total against 10,000 basis points and check for a positive gross amount. These checks do not transfer funds or independently verify an agreement.",
      action: { label: "Request Pilot →", href: pilotMailto("SettlementCheck") },
    },
    {
      name: "ProvenanceCheck™",
      useCase: "Checks of supplied media identifiers, fingerprint, rights flag, and split total.",
      badge: "REFERENCE MODULE",
      body: "The form can hash selected audio bytes locally. The endpoint checks supplied fields and declarations; it does not independently establish ownership or licensing rights.",
      action: { label: "Request Pilot →", href: pilotMailto("ProvenanceCheck") },
    },
    {
      name: "GovernanceCheck™",
      useCase: "Configured confidence and amount thresholds for structured model-output declarations.",
      badge: "REFERENCE MODULE",
      body: "Compare submitted confidence, transaction amount, override flag, and model provenance with the configured rules. PASS is not a collected approval, legal authorization, or permission to execute.",
      action: { label: "Request Pilot →", href: pilotMailto("GovernanceCheck") },
    },
    {
      name: "EdgeVerify™",
      useCase: "Checks of supplied attestation, telemetry, and queue-hash fields.",
      badge: "REFERENCE MODULE",
      body: "Evaluate the declared node-attestation flag, telemetry-within-bounds flag, and presence of a queue hash. These checks do not independently authenticate a physical device or sensor.",
      action: { label: "Request Pilot →", href: pilotMailto("EdgeVerify") },
    },
  ];

  return (
    <div className="space-y-16">
      <div className="space-y-6">
        <section className="cc-hero rounded-3xl border border-white/10 bg-ink p-6 text-left shadow-hero sm:p-10 lg:p-12">
          <p className="max-w-3xl font-display text-[11px] font-medium uppercase leading-relaxed tracking-[0.16em] text-blue-200 sm:text-xs">
            DETERMINISTIC ACCOUNT CONSISTENCY CHECKS • BROWSER-SIDE ACCOUNT MASKING
          </p>
          <h1 className="mt-5 max-w-4xl font-display text-3xl font-semibold leading-tight tracking-tight text-white sm:text-4xl lg:text-5xl">
            Catch Inconsistent Account Dates, Balances, and Statuses.
          </h1>
          <p className="mt-5 font-display text-lg font-medium leading-snug text-blue-200 sm:text-xl">
            ClearCheck™ — Account Consistency Verification
          </p>
          <p className="mt-4 max-w-3xl text-sm leading-relaxed text-slate-300 sm:text-base">
            Enter account dates, balances, and statuses. ClearCheck™ masks account numbers in your browser before submission, runs fixed timeline, balance, and status-consistency checks, and returns findings with a SHA-256-derived Check ID.
          </p>
          <div className="mt-7 rounded-lg bg-white text-left">
            <ClearCheckScopeNotice privacy />
          </div>
          <div className="mt-7 flex flex-col gap-3 sm:flex-row">
            <button
              onClick={scrollToClearCheck}
              className="cc-button-primary focus-ring"
            >
              Run Free Consistency Preview
            </button>
            <a
              href={PILOT_MAILTO}
              className="focus-ring inline-flex min-h-12 items-center justify-center rounded-lg border border-white/30 px-5 py-3 text-center font-display text-sm font-medium text-white transition-colors hover:border-white/60 hover:bg-white/10"
            >
              Request Pilot
            </a>
          </div>
          <p className="mt-4 max-w-3xl text-xs leading-relaxed text-slate-300">
            Preview the finding count and summary first. Full findings require unlocked access. Review the current price and terms in Stripe before paying.
          </p>
        </section>

        <section aria-label="What ClearCheck actually checks" className="cc-card overflow-hidden">
          <dl className="grid grid-cols-1 gap-px bg-line md:grid-cols-3">
            {VALUE_CARDS.map((card) => (
              <div key={card.title} className="flex flex-col bg-white p-6 sm:p-7">
                <dt className="font-display text-base font-semibold text-ink">{card.title}</dt>
                <dd className="mt-3 text-sm leading-relaxed text-slate-600">{card.body}</dd>
              </div>
            ))}
          </dl>
        </section>
      </div>

      <section aria-label="Account consistency workflow" className="cc-card p-6 sm:p-8">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <h2 className="font-display text-lg font-semibold text-ink">
            Account Consistency Workflow
          </h2>
          <span className="cc-pill border-blue-200 bg-blue-50 text-signal">
            <span className="h-1.5 w-1.5 rounded-full bg-current" aria-hidden="true" />
            Fixed Rules. Informational Findings.
          </span>
        </div>
        <ol className="mt-6 flex flex-col gap-3 sm:flex-row sm:items-center">
          {CONTRACT_STAGES.map((stage, i) => (
            <li key={stage} className="flex flex-1 items-center gap-3">
              <span className="flex w-full items-center gap-3 rounded-xl border border-line bg-paper px-4 py-4 font-display text-sm font-semibold text-ink">
                <span className="text-signal">{i + 1}.</span>
                {stage}
              </span>
              {i < CONTRACT_STAGES.length - 1 && <span aria-hidden="true" className="hidden text-slate-300 sm:block">→</span>}
            </li>
          ))}
        </ol>
        <p className="mt-5 max-w-3xl text-xs leading-relaxed text-slate-600">{CHECK_ID_NOTICE}</p>
      </section>

      <section aria-labelledby="solutions-heading" className="border-t border-line pt-10">
        <h2 id="solutions-heading" className="font-display text-2xl font-semibold tracking-tight text-ink">
          Explore the Existing Verification Modules
        </h2>
        <p className="mt-3 max-w-2xl text-sm leading-relaxed text-slate-600">
          Each module checks its own supplied fields and declarations. Their findings do not execute payments, change records, or provide professional advice.
        </p>
        <ProductAccordion products={products} />
      </section>

      <section aria-labelledby="verification-scenario-heading" className="cc-card p-6 sm:p-8">
        <p className="font-display text-xs font-semibold uppercase tracking-[0.15em] text-signal">
          ILLUSTRATIVE ACCOUNT-CONSISTENCY EXAMPLE
        </p>
        <h2 id="verification-scenario-heading" className="mt-3 font-display text-xl font-semibold leading-snug text-ink">
          Spot a Past-Due Amount That Exceeds the Reported Balance
        </h2>
        <p className="mt-4 text-sm leading-relaxed text-ink/70">
          If an entered account has a reported balance of $500 and a past-due amount of $700, the implemented balance comparison flags that inconsistency. This is an example of a rule, not a customer result or a legal conclusion.
        </p>
        <p className="mt-5 rounded-xl border border-blue-100 bg-blue-50 p-4 text-sm leading-relaxed text-slate-700">
          The finding code is <code className="break-all font-semibold text-signal">PAST_DUE_EXCEEDS_BALANCE</code>. The check returns a finding summary and a hash-derived <code>chk_...</code> Check ID; it does not issue a cryptographic signature or block a financial transaction.
        </p>
      </section>

      <section id="clearcheck-module" aria-labelledby="clearcheck-heading" className="scroll-mt-8 border-t border-line pt-10">
        <p className="mb-3 font-display text-xs uppercase tracking-[0.2em] text-signal">
          CLEARCHECK™ · ACCOUNT TIMELINE, BALANCE &amp; STATUS CHECKS
        </p>
        <div className="mb-6 flex flex-wrap items-center gap-3">
          <h2 id="clearcheck-heading" className="font-display text-2xl font-semibold tracking-tight text-ink">
            Enter Your Account Data for a Consistency Preview
          </h2>
          <span className="cc-pill border-blue-200 bg-blue-50 text-signal">
            <span className="h-1.5 w-1.5 rounded-full bg-current" />
            Informational Only
          </span>
        </div>
        <p className="mb-7 max-w-2xl text-sm leading-relaxed text-slate-600">
          Three steps: enter account details, review the consistency preview, and retrieve the full findings when access is unlocked. Browser-side masking applies to account numbers, not every field.
        </p>
        <ClearCheckPage apiKey={apiKey} trialSessionId={trialSessionId} inputContext={<InstitutionalGateSelector />} />
      </section>
    </div>
  );
}

export function InstitutionalGateSelector() {
  const [activeMode, setActiveMode] = useState(0);

  return (
    <div className="space-y-3">
      <div role="group" aria-label="Account check examples" className="cc-card flex flex-col gap-2 p-2 sm:flex-row">
        {GATE_MODES.map((mode, index) => (
          <button
            key={mode.label}
            type="button"
            aria-pressed={activeMode === index}
            aria-controls="gate-mode-context"
            onClick={() => setActiveMode(index)}
            className={`focus-ring min-h-11 flex-1 rounded-lg px-4 py-3 text-left font-display text-sm font-medium transition-colors ${
              activeMode === index ? "bg-signal text-white" : "text-slate-600 hover:bg-slate-50 hover:text-ink"
            }`}
          >
            {mode.label}
          </button>
        ))}
      </div>
      <div id="gate-mode-context" role="status" aria-live="polite" className="rounded-xl border border-blue-100 bg-blue-50/60 p-5">
        <p className="text-sm leading-relaxed text-ink/75">{GATE_MODES[activeMode].context}</p>
        <p className="mt-3 font-display text-xs font-semibold text-signal">{GATE_MODES[activeMode].output}</p>
      </div>
    </div>
  );
}

function ProductAccordion({ products }) {
  const [openIndex, setOpenIndex] = useState(0);

  return (
    <div className="cc-card mt-6 divide-y divide-line">
      {products.map((p, i) => {
        const open = openIndex === i;
        const panelId = `product-panel-${i}`;
        const buttonId = `product-button-${i}`;
        return (
          <div key={p.name}>
            <h3>
              <button
                id={buttonId}
                aria-expanded={open}
                aria-controls={panelId}
                onClick={() => setOpenIndex(open ? -1 : i)}
                className="focus-ring flex w-full items-center justify-between gap-3 rounded-xl px-5 py-5 text-left transition-colors hover:bg-slate-50 sm:px-7"
              >
                <span className="flex flex-wrap items-center gap-3">
                  <span className="font-display text-sm font-semibold text-ink sm:text-base">{p.name}</span>
                  <span className={`cc-pill text-[11px] uppercase tracking-wide ${BADGE_STYLES[p.badge]}`}>
                    <span className="h-1.5 w-1.5 rounded-full bg-current" aria-hidden="true" />
                    {p.badge}
                  </span>
                </span>
                <span aria-hidden="true" className={`text-ink/40 transition-transform ${open ? "rotate-180" : ""}`}>▾</span>
              </button>
            </h3>
            <p className="px-5 pb-4 text-sm leading-relaxed text-slate-600 sm:px-7">{p.useCase}</p>
            <div id={panelId} role="region" aria-labelledby={buttonId} hidden={!open} className="px-5 pb-6 sm:px-7">
              <p className="text-sm leading-relaxed text-slate-600">{p.body}</p>
              {p.action.href ? (
                <a href={p.action.href} className="focus-ring mt-3 inline-block rounded py-1 font-display text-sm font-semibold text-signal transition-colors hover:text-signal-hover">{p.action.label}</a>
              ) : (
                <button onClick={p.action.onClick} className="focus-ring mt-3 rounded py-1 font-display text-sm font-semibold text-signal transition-colors hover:text-signal-hover">{p.action.label}</button>
              )}
            </div>
          </div>
        );
      })}
    </div>
  );
}
