import { describe, expect, it } from "vitest";
import { sampleAuction } from "./fixtures";
import { barGeom, buildRows, domainMs, makeScale, nextSort, sortBidders, tickStep, ticks } from "./geometry";

describe("scale", () => {
  it("maps offsets linearly and clamps to the axis", () => {
    const s = makeScale(2000, 400);
    expect(s.x(0)).toBe(0);
    expect(s.x(500)).toBe(100);
    expect(s.x(1500)).toBe(300);
    expect(s.x(2000)).toBe(400);
    expect(s.x(5000)).toBe(400);
    expect(s.x(-10)).toBe(0);
  });

  it("gives bars a minimum width", () => {
    const s = makeScale(1000, 500);
    expect(barGeom(s, 10, 212)).toEqual({ x: 5, w: 101 });
    expect(barGeom(s, 300, 300)).toEqual({ x: 150, w: 2 });
    expect(barGeom(s, null, null)).toEqual({ x: 0, w: 2 });
  });

  it("picks round ticks", () => {
    expect(tickStep(1600)).toBe(500);
    expect(ticks(1600)).toEqual([0, 500, 1000, 1500]);
    expect(tickStep(90)).toBe(20);
    expect(ticks(2100)).toEqual([0, 500, 1000, 1500, 2000]);
  });
});

describe("domain", () => {
  it("covers the timeout, late bids, GAM and the render, not the viewable marker", () => {
    const a = sampleAuction();
    // Render at 1705 ms is the furthest point (late bid 1720 is further): 1720 * 1.05 -> 1806 -> 1810
    expect(domainMs(a)).toBe(1810);
    a.bidders = [];
    a.ad_units = [];
    a.pbs = [];
    expect(domainMs(a)).toBe(1590); // max(timeout 1500, duration 1505) * 1.05, rounded up to 10
  });

  it("puts the timeout line where the scale says", () => {
    const a = sampleAuction();
    const s = makeScale(domainMs(a), 362);
    expect(s.x(a.timeout_ms ?? 0)).toBeCloseTo((1500 / 1810) * 362, 6);
  });
});

describe("rows", () => {
  it("orders bidders: win, bids by CPM, then late, then no bid", () => {
    const order = sortBidders(sampleAuction().bidders).map((b) => b.code);
    expect(order).toEqual(["pubmatic", "rubicon", "ttd_s2s", "onetag", "ix"]);
  });

  it("lays out bids, Prebid Server with seats, the rest, then GAM and render", () => {
    const rows = buildRows(sampleAuction());
    expect(rows.map((r) => `${r.kind}:${r.label}`)).toEqual([
      "bidder:pubmatic",
      "bidder:rubicon",
      "pbs:Prebid Server",
      "seat:ttd_s2s",
      "seat:openx_s2s",
      "bidder:onetag",
      "bidder:ix",
      "gam:Google Ad Manager",
      "render:Render",
    ]);
    // ttd_s2s is shown as a seat, not repeated as a bidder row.
    expect(rows.filter((r) => r.label === "ttd_s2s")).toHaveLength(1);
    expect(rows[0]?.row).toBe(21);
    expect(rows[5]?.marker).toBe(1720);
    expect(rows[6]?.row).toBeNull();
    expect(rows[7]?.row).toBe(40);
  });
});

describe("table sort", () => {
  it("flips the same key and starts numbers descending, text ascending", () => {
    expect(nextSort("-time", "time")).toBe("time");
    expect(nextSort("time", "time")).toBe("-time");
    expect(nextSort("-time", "top")).toBe("-top");
    expect(nextSort("-time", "unit")).toBe("unit");
    expect(nextSort("unit", "unit")).toBe("-unit");
  });
});
