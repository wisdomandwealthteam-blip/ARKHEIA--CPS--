// src/components/ResultPanel.jsx
import RiskTierBadge from "./RiskTierBadge";
import JurisdictionMeta from "./JurisdictionMeta";

const SEVERITY_STYLES = {
  low: "cc-pill-pass",
  medium: "cc-pill-hold",
  high: "cc-pill-high",
};

function SeverityBadge({ severity }) {
  const style =
    SEVERITY_STYLES[String(severity).toLowerCase()] ||
    "border-slate-200 bg-slate-100 text-slate-600";
  return (
    <span
      className={`cc-pill uppercase tracking-wide ${style}`}
    >
      <span className="h-1.5 w-1.5 rounded-full bg-current" aria-hidden="true" />
      {severity}
    </span>
  );
}

export default function ResultPanel({ result, error, loading, variant = "risk" }) {
  if (loading) {
    return (
      <div role="status" className="cc-card flex items-center gap-3 p-6 text-sm text-slate-600">
        <span aria-hidden="true" className="h-4 w-4 animate-spin rounded-full border-2 border-slate-200 border-t-signal" />
        {variant === "clearcheck" ? "Loading report..." : "Evaluating..."}
      </div>
    );
  }

  if (error) {
    return (
      <div role="alert" className="rounded-2xl border border-risk-high-border bg-risk-high-bg p-6">
        <p className="font-display text-sm font-medium text-risk-high">
          {variant === "clearcheck" ? "Report unavailable" : "Evaluation failed"}
        </p>
        <p className="mt-1 text-sm text-ink/70">{error.message}</p>
      </div>
    );
  }

  if (!result) {
    return (
      <div className="rounded-2xl border border-dashed border-slate-300 bg-white p-6 text-sm text-slate-500">
        {variant === "clearcheck"
          ? "No report loaded yet."
          : "Submit the form to see a risk evaluation."}
      </div>
    );
  }

  if (variant === "clearcheck") {
    return <ClearCheckReport report={result} />;
  }

  return (
    <div className="cc-card p-5 sm:p-7">
      <div className="flex items-center justify-between">
        <p className="font-display text-xs font-semibold uppercase tracking-wide text-slate-500">
          {result.type} risk result
        </p>
        <RiskTierBadge tier={result.risk_tier} />
      </div>
      <p className="mt-3 font-display text-4xl font-semibold text-ink">
        {result.risk_score}
        <span className="ml-1 text-lg font-normal text-ink/40">/100</span>
      </p>
      <div className="mt-4 space-y-1.5 border-t border-ink/10 pt-4">
        {Object.entries(result.raw).map(([key, value]) => (
          <div key={key} className="flex items-center justify-between text-sm">
            <span className="text-ink/60">{key.replace(/_/g, " ")}</span>
            <span className="font-display font-medium tabular-nums text-ink">{value}</span>
          </div>
        ))}
      </div>
      <p className="mt-4 text-xs text-slate-500">Model: {result.model_version}</p>
    </div>
  );
}

function ClearCheckReport({ report }) {
  return (
    <div className="cc-card p-5 sm:p-7">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0 flex-1 basis-60">
          <p className="font-display text-base font-semibold text-ink">
            ClearCheck™ Deterministic Account Consistency Report
          </p>
          <p className="mt-2 break-all font-mono text-xs leading-relaxed text-slate-500">
            SHA-256-derived Check ID: {report.check_id}
          </p>
        </div>
        <span className="cc-pill cc-pill-pass shrink-0 uppercase tracking-wide">
          <span className="h-1.5 w-1.5 rounded-full bg-current" aria-hidden="true" />
          Unlocked
        </span>
      </div>

      <p className="mt-4 font-display text-4xl font-semibold text-ink">
        {report.findings_count}
        <span className="ml-2 text-lg font-normal text-ink/40">
          finding{report.findings_count === 1 ? "" : "s"}
        </span>
      </p>

      {report.findings.length === 0 ? (
        <p className="mt-4 border-t border-ink/10 pt-4 text-sm text-ink/55">
          No inconsistencies detected by the configured account-data checks.
        </p>
      ) : (
        <div className="mt-6 space-y-4 border-t border-line pt-6">
          {report.findings.map((f, i) => (
            <div key={i} className="rounded-xl border border-line bg-paper/70 p-4 sm:p-5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="break-all font-mono text-xs font-semibold leading-relaxed text-ink">
                  {f.code}
                </span>
                <SeverityBadge severity={f.severity} />
              </div>
              <p className="mt-3 text-sm leading-relaxed text-slate-700">{f.description}</p>
              <p className="mt-3 break-words font-mono text-xs leading-relaxed text-slate-500">
                account {f.account_ref} · field: {f.field.replace(/_/g, " ")}
              </p>
            </div>
          ))}
        </div>
      )}

      <div className="mt-5">
        <JurisdictionMeta
          jurisdiction={report.jurisdiction}
          metadata={report.jurisdiction_metadata}
        />
      </div>

      <p className="mt-5 border-t border-line pt-5 text-xs leading-relaxed text-slate-600">
        {report.notice}
      </p>
    </div>
  );
}
