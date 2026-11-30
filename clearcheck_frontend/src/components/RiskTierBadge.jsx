// src/components/RiskTierBadge.jsx
const TIER_STYLES = {
  PASS: "cc-pill-pass",
  UNLOCKED: "cc-pill-pass",
  LOW: "cc-pill-pass",
  HOLD: "cc-pill-hold",
  MEDIUM: "cc-pill-hold",
  MODERATE: "cc-pill-hold",
  ELEVATED: "cc-pill-hold",
  HIGH: "cc-pill-high",
};

export default function RiskTierBadge({ tier }) {
  const style = TIER_STYLES[tier] || "border-slate-200 bg-slate-100 text-slate-600";
  return (
    <span
      className={`cc-pill uppercase tracking-wide ${style}`}
    >
      <span className="h-1.5 w-1.5 rounded-full bg-current" aria-hidden="true" />
      {tier}
    </span>
  );
}
