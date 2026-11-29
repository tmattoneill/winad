import { describe, expect, it } from "vitest";
import { response } from "./fixtures";
import { kpiDelta, kpiDisplay } from "./kpi";

const k = response().kpis;

describe("KPI tiles", () => {
  it("formats values with their units", () => {
    expect(kpiDisplay(k.auctions)).toEqual({ value: "38", unit: "" });
    expect(kpiDisplay(k.bid_rate)).toEqual({ value: "13.8", unit: "%" });
    expect(kpiDisplay(k.rendered)).toEqual({ value: "31", unit: "/ 38" });
    expect(kpiDisplay(k.observed_ecpm)).toEqual({ value: "$3.03", unit: "obs." });
    expect(kpiDisplay({ ...k.win_rate, value: null })).toEqual({ value: "–", unit: "" });
  });

  it("shows deltas in points for rates and colours them by which way is good", () => {
    expect(kpiDelta("auctions", k.auctions)).toEqual({ text: "+4", tone: null });
    expect(kpiDelta("bid_rate", k.bid_rate)).toEqual({ text: "-3.1 pt", tone: "warn" });
    expect(kpiDelta("timeout_rate", k.timeout_rate)).toEqual({ text: "+1.2 pt", tone: "warn" });
    expect(kpiDelta("observed_ecpm", k.observed_ecpm)).toEqual({ text: "-$0.410", tone: "warn" });
    expect(kpiDelta("timeout_rate", { ...k.timeout_rate, delta: -2 })).toEqual({ text: "-2.0 pt", tone: "ok" });
    expect(kpiDelta("win_rate", k.win_rate)).toBeNull();
  });
});
