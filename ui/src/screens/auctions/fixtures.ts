// Sample auction data for the auctions tests (shapes as the API sends them).

import type { Auction, Bidder } from "../../api/auctions";

export function bidder(code: string, outcome: Bidder["outcome"], start: number, end: number | null, extra: Partial<Bidder> = {}): Bidder {
  return {
    code,
    vendor: null,
    source: "client",
    units: ["div-1"],
    start_ms: start,
    end_ms: end,
    ms: end === null ? null : end - start,
    outcome,
    bids: [],
    top: null,
    late_bid: null,
    won: outcome === "won",
    no_bid_units: [],
    timeout_units: [],
    rejected: [],
    requests: [],
    join: null,
    pbs_seat: false,
    source_of_values: "hook",
    ...extra,
  };
}

function bid(cpm: number, t: number, late = false) {
  return { cpm, currency: "USD", size: "300x250", media: "banner", adomain: [], dsp: null, deal_id: null, creative_id: null, t_ms: t, late, source: "hook" as const };
}

export function sampleAuction(): Auction {
  // Prebid Server returned 0.95; Prebid ran the auction on 0.90: a bid adjustment.
  const adjusted = {
    ...bid(0.9, 310),
    bidder_bid: { cpm: 0.95, currency: "USD", via: "pbs" as const },
    price_step: { kind: "adjusted" as const, pct: -5.3 },
  };
  return {
    id: "a1",
    n: 1,
    confidence: "hook",
    run_id: 1,
    target: "T",
    time: 1000,
    end_time: 1001.505,
    ended: true,
    duration_ms: 1505,
    timeout_ms: 1500,
    prebid: { instance: "pbjs", version: "v9.19.0" },
    bidders: [
      bidder("ix", "no_bid", 14, 150),
      bidder("onetag", "late", 16, 1505, { late_bid: bid(2.1, 1720, true) }),
      bidder("rubicon", "bid", 12, 400, { top: bid(1.2, 400), requests: [{ row: 22, host: "r", method: "GET", status: 200, failed: false, start_ms: 22, end_ms: 402, ms: 380, source: "network" }], join: "vendor+time" }),
      bidder("pubmatic", "won", 10, 212, { top: bid(1.84, 212), requests: [{ row: 21, host: "p", method: "POST", status: 200, failed: false, start_ms: 20, end_ms: 215, ms: 195, source: "network" }], join: "tid" }),
      bidder("ttd_s2s", "bid", 5, 310, { source: "s2s", pbs_seat: true, top: adjusted }),
    ],
    pbs: [
      {
        row: 30, host: "pbs.example", method: "POST", status: 200, failed: false, start_ms: 8, end_ms: 308, ms: 300, source: "network",
        seats: [
          { seat: "ttd_s2s", vendor: "The Trade Desk", ms: 180, start_ms: 8, end_ms: 188, outcome: "bid", bids: [], hook_bid: adjusted, hook_bidder: "ttd_s2s", errors: [], source: "hook" },
          { seat: "openx_s2s", vendor: "OpenX", ms: 120, start_ms: 8, end_ms: 128, outcome: "no_bid", bids: [], hook_bid: null, hook_bidder: null, errors: [], source: "network" },
        ],
        seats_called: 2, seats_bid: 1, parsed: true,
      },
    ],
    ad_units: [
      {
        code: "div-1", media_types: ["banner"], sizes: ["300x250"], gpt_path: "/123/sidebar",
        targeting: { hb_pb: "1.80", hb_bidder: "pubmatic" }, slot_requested_ms: 1550,
        gam: { row: 40, host: "gam", method: "GET", status: 200, failed: false, start_ms: 1556, end_ms: 1652, ms: 96, source: "network", join: "hb_adid", ad_unit: "/123/sidebar", hb: { hb_pb: "1.80" }, refresh_count: "3" },
        render: { t_ms: 1705, empty: false, size: "300x250", advertiser_id: 1, line_item_id: null, creative_id: null, backfill: false, source: "hook" },
        viewable: { t_ms: 4000, source: "hook" },
        winner: null, prebid_render: null, refresh_index: 0,
      },
    ],
    not_requested: [],
    summary: { asked: 5, responded: 4, bid: 3, timed_out: 1, late: 1, rejected: 0, top_bid: null, winners: [], gam: true, rendered: true, viewable: true, result: "viewable" },
    notes: [],
  } as Auction;
}
