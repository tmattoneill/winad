import { describe, expect, it } from "vitest";
import type { BidderRow } from "../../api/live";
import { DEFAULT_SORT, nextSort, reverseSort, sortLabel, sortRows } from "./sort";

const row = (bidder: string, over: Partial<BidderRow>): BidderRow =>
  ({
    bidder,
    category: "ssp",
    path: "client",
    req: 10,
    net_req: 10,
    slots: 10,
    open: 0,
    bids: 0,
    no_bids: 0,
    bid_rate: 0,
    won: 0,
    timeouts: 0,
    errors: 0,
    median_ms: null,
    p95_ms: null,
    latency_source: null,
    last_cpm: null,
    max_cpm: null,
    currency: null,
    obs: [],
    obs_value: null,
    obs_currency: null,
    rendered: 0,
    bought: 0,
    spark: [],
    state: "silent",
    last_row: null,
    last_t: null,
    ...over,
  }) as BidderRow;

const rows = [
  row("OpenX", { bids: 0, median_ms: 88 }),
  row("PubMatic", { bids: 96, obs_value: 0.029, median_ms: 212, state: "healthy" }),
  row("Magnite", { bids: 71, obs_value: 0.021, median_ms: 301, state: "healthy" }),
  row("Criteo", { bids: null, median_ms: 122, state: "unknown" }),
  row("OneTag", { bids: 6, median_ms: 1210, state: "slow" }),
];

const names = (r: BidderRow[]) => r.map((x) => x.bidder);

describe("sortRows", () => {
  it("sorts by observed value descending by default, missing values last", () => {
    expect(DEFAULT_SORT).toBe("-obs");
    expect(names(sortRows(rows, DEFAULT_SORT))).toEqual(["PubMatic", "Magnite", "Criteo", "OneTag", "OpenX"]);
  });

  it("keeps nulls last in both directions", () => {
    expect(names(sortRows(rows, "-bids"))).toEqual(["PubMatic", "Magnite", "OneTag", "OpenX", "Criteo"]);
    expect(names(sortRows(rows, "bids"))).toEqual(["OpenX", "OneTag", "Magnite", "PubMatic", "Criteo"]);
  });

  it("sorts names, numbers and states", () => {
    expect(names(sortRows(rows, "bidder"))).toEqual(["Criteo", "Magnite", "OneTag", "OpenX", "PubMatic"]);
    expect(names(sortRows(rows, "-median_ms"))[0]).toBe("OneTag");
    expect(names(sortRows(rows, "state"))[0]).toBe("OpenX"); // silent first: the problems
  });

  it("does not mutate its input", () => {
    const before = names(rows);
    sortRows(rows, "bidder");
    expect(names(rows)).toEqual(before);
  });
});

describe("s / S", () => {
  it("s moves to the next column; numbers start descending", () => {
    expect(nextSort("-obs")).toBe("bidder");
    expect(nextSort("bidder")).toBe("path");
    expect(nextSort("path")).toBe("-req");
    expect(nextSort("-state")).toBe("-obs");
  });

  it("S reverses", () => {
    expect(reverseSort("-obs")).toBe("obs");
    expect(reverseSort("obs")).toBe("-obs");
    expect(sortLabel("-obs")).toBe("sorted by obs. value, descending");
  });
});
