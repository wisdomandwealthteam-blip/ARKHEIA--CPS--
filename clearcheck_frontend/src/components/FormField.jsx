// src/components/FormField.jsx
export default function FormField({
  label,
  id,
  type = "number",
  value,
  onChange,
  min,
  max,
  step,
  hint,
  required = true,
}) {
  return (
    <div className="flex min-w-0 flex-col gap-2">
      <label htmlFor={id} className="font-display text-sm font-medium text-ink">
        {label}
      </label>
      <input
        id={id}
        type={type}
        value={value}
        onChange={(e) => onChange(type === "number" ? e.target.valueAsNumber : e.target.value)}
        min={min}
        max={max}
        step={step}
        required={required}
        className="cc-control focus-ring"
      />
      {hint && <p className="text-xs leading-relaxed text-slate-500">{hint}</p>}
    </div>
  );
}
