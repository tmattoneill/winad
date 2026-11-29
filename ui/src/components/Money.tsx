import { fmtMoney } from "./format";
import "./components.css";

export type MoneySource = "hook" | "network" | "ref";

export interface MoneyProps {
  value: number | null | undefined;
  currency: string | null | undefined;
  /** "cpm" for a bid price, "obs." for observed Prebid value (spec section 3). */
  unit?: "cpm" | "obs." | null;
  /** Where the number came from; hook values win over parsed network values. */
  source?: MoneySource | null;
  /** Hook and network values disagree: shows a ≠ marker (the drawer shows both). */
  disagree?: boolean;
  title?: string;
}

/** A money cell: value, unit and source badge, e.g. `$1.84 cpm (hook)`, `$0.094 obs.` */
export default function Money({ value, currency, unit, source, disagree, title }: MoneyProps) {
  return (
    <span className={`money${source === "ref" ? " money-ref" : ""}`} title={title}>
      <span className="money-value">{fmtMoney(value, currency)}</span>
      {unit && <span className="money-unit">{unit}</span>}
      {source && <span className="money-src">({source})</span>}
      {disagree && (
        <span className="money-ne warn" title="Hook and network values disagree">
          ≠
        </span>
      )}
    </span>
  );
}
