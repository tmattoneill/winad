// KPI tile values and deltas for the Brief (spec section 5.1). Pure functions, tested.

import type { Kpi, KpiKey } from "../../api/findings";
import { fmtInt, fmtMoney } from "../../components/format";

export const KPI_ORDER: KpiKey[] = [
  "auctions",
  "bid_rate",
  "win_rate",
  "timeout_rate",
  "rendered",
  "viewable",
  "observed_ecpm",
  "observed_value_per_hour",
];

/** Which way is good: a rise in timeouts is bad, a rise in bid rate good; auctions neutral. */
const HIGHER_IS_BETTER: Record<KpiKey, boolean | null> = {
  auctions: null,
  bid_rate: true,
  win_rate: true,
  timeout_rate: false,
  rendered: true,
  viewable: true,
  observed_ecpm: true,
  observed_value_per_hour: true,
};

export function isMoney(k: Kpi): boolean {
  return k.unit === "obs.";
}

/** The big number and its unit, e.g. {value: "13.8", unit: "%"}, {value: "31", unit: "/ 38"}. */
export function kpiDisplay(k: Kpi): { value: string; unit: string } {
  if (k.value === null) return { value: "–", unit: "" };
  if (isMoney(k)) return { value: fmtMoney(k.value, k.currency), unit: "obs." };
  if (k.unit === "%") return { value: k.value.toFixed(1), unit: "%" };
  if (k.of !== null) return { value: fmtInt(k.value), unit: `/ ${fmtInt(k.of)}` };
  return { value: fmtInt(k.value), unit: k.unit };
}

export interface Delta {
  text: string; // "+0.4 pt", "-$0.41", "+4"
  tone: "ok" | "warn" | null;
}

export function kpiDelta(key: KpiKey, k: Kpi): Delta | null {
  if (k.delta === null || k.delta === undefined) return null;
  const d = k.delta;
  const sign = d > 0 ? "+" : d < 0 ? "-" : "±";
  let text: string;
  if (isMoney(k)) text = `${sign}${fmtMoney(Math.abs(d), k.currency)}`;
  else if (k.unit === "%") text = `${sign}${Math.abs(d).toFixed(1)} pt`;
  else text = `${sign}${fmtInt(Math.abs(d))}`;
  const better = HIGHER_IS_BETTER[key];
  const tone = better === null || d === 0 ? null : d > 0 === better ? "ok" : "warn";
  return { text, tone };
}
