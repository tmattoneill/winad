import "./components.css";

export interface MeterProps {
  /** Share from 0 to 1. */
  value: number;
  tone?: "accent" | "crit" | "warn" | "ok" | "info" | "ref";
  title?: string;
}

/** A thin horizontal bar for a share. */
export default function Meter({ value, tone = "accent", title }: MeterProps) {
  const pct = Math.max(0, Math.min(1, Number.isFinite(value) ? value : 0)) * 100;
  return (
    <span
      className="meter"
      title={title}
      role="meter"
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={Math.round(pct)}
    >
      <span className={`meter-fill meter-${tone}`} style={{ width: `${pct}%` }} />
    </span>
  );
}
