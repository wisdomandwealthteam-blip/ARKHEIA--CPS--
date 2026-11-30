// src/components/SubscriptionStatusBadge.jsx
const STATUS_STYLES = {
  active: "cc-pill-pass",
  trialing: "cc-pill-pass",
  free: "border-slate-200 bg-slate-50 text-slate-600",
  past_due: "cc-pill-hold",
  canceled: "cc-pill-high",
};

export default function SubscriptionStatusBadge({ status }) {
  const style = STATUS_STYLES[status] || "border-slate-200 bg-slate-100 text-slate-600";
  return (
    <span
      className={`cc-pill uppercase tracking-wide ${style}`}
    >
      <span className="h-1.5 w-1.5 rounded-full bg-current" aria-hidden="true" />
      {status.replace(/_/g, " ")}
    </span>
  );
}
