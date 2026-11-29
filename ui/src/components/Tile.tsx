import type { ReactNode } from "react";
import "./components.css";

export interface TileProps {
  label: string;
  value: ReactNode;
  unit?: string;
  note?: ReactNode;
  tone?: "crit" | "warn" | "ok" | "info";
  onClick?: () => void;
}

/** A KPI tile: label, big monospace value with unit, and a note line. Clickable when it
 * leads to the rows behind it ("every number is a door"). */
export default function Tile({ label, value, unit, note, tone, onClick }: TileProps) {
  const body = (
    <>
      <span className="tile-label">{label}</span>
      <span className={`tile-value${tone ? ` ${tone}` : ""}`}>
        {value}
        {unit && <span className="tile-unit"> {unit}</span>}
      </span>
      {note !== undefined && <span className="tile-note">{note}</span>}
    </>
  );
  return onClick ? (
    <button type="button" className="tile clickable" onClick={onClick}>
      {body}
    </button>
  ) : (
    <div className="tile">{body}</div>
  );
}
