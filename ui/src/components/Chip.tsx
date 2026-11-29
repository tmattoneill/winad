import type { ReactNode } from "react";
import "./components.css";

export type Tone = "neutral" | "accent" | "crit" | "warn" | "ok" | "info";

export interface ChipProps {
  children: ReactNode;
  tone?: Tone;
  title?: string;
  onClick?: () => void;
  onRemove?: () => void;
}

/** A small label: a filter term, a category, a state. */
export default function Chip({ children, tone = "neutral", title, onClick, onRemove }: ChipProps) {
  const className = `chip chip-${tone}${onClick ? " clickable" : ""}`;
  const remove = onRemove && (
    <button
      type="button"
      className="chip-x"
      aria-label="Remove"
      onClick={(e) => {
        e.stopPropagation();
        onRemove();
      }}
    >
      ×
    </button>
  );
  if (onClick) {
    return (
      <span className={className} title={title} role="button" tabIndex={0} onClick={onClick}
        onKeyDown={(e) => {
          if (e.key === "Enter") onClick();
        }}
      >
        {children}
        {remove}
      </span>
    );
  }
  return (
    <span className={className} title={title}>
      {children}
      {remove}
    </span>
  );
}
