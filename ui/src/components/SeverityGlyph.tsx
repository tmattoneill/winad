import "./components.css";

export type Severity = "crit" | "warn" | "ok" | "info" | "ref";

const GLYPH: Record<Severity, string> = { crit: "●", warn: "▲", ok: "✓", info: "i", ref: "·" };
const LABEL: Record<Severity, string> = { crit: "CRIT", warn: "WARN", ok: "OK", info: "INFO", ref: "REF" };

/** State is never colour alone (spec section 7): a glyph, a colour and optionally a label. */
export default function SeverityGlyph({ level, label = false }: { level: Severity; label?: boolean }) {
  return (
    <span className={`sev sev-${level}`} title={LABEL[level]}>
      <span className="sev-glyph" aria-hidden="true">
        {GLYPH[level]}
      </span>
      {label ? <span className="sev-label">{LABEL[level]}</span> : <span className="sr-only">{LABEL[level]}</span>}
    </span>
  );
}
