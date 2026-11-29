import "./components.css";

export type Severity = "crit" | "warn" | "ok" | "info" | "insight" | "ref";

const GLYPH: Record<Severity, string> = { crit: "●", warn: "▲", ok: "✓", info: "i", insight: "◆", ref: "·" };
const LABEL: Record<Severity, string> = {
  crit: "CRIT",
  warn: "WARN",
  ok: "OK",
  info: "INFO",
  insight: "INSIGHT",
  ref: "REF",
};

/** State is never colour alone (spec section 7): a glyph, a colour and optionally a label.
 * `insight` (◆, accent) marks a finding that is not a problem (spec section 4). */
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
