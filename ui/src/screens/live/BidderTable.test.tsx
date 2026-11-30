import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import type { BidderRow } from "../../api/live";
import BidderTable from "./BidderTable";

afterEach(cleanup);

const row = (bidder: string, unmapped: boolean): BidderRow =>
  ({
    bidder, category: "ssp", path: "client", req: 1, net_req: 1, slots: 1, open: 0, bids: 1, no_bids: 0,
    bid_rate: 100, won: 0, timeouts: 0, errors: 0, median_ms: null, p95_ms: null, latency_source: null,
    last_cpm: null, max_cpm: null, currency: null, obs: [], obs_value: null, obs_currency: null, rendered: 0,
    bought: 0, spark: [], state: "healthy", last_row: null, last_t: null, unmapped,
  }) as BidderRow;

describe("BidderTable", () => {
  it("marks unmapped bidder codes with a link to Admin", () => {
    render(
      <BidderTable
        rows={[row("zzcode", true), row("PubMatic", false)]}
        sort="-bids"
        onSort={() => undefined}
        selected={null}
        onSelect={() => undefined}
        onActivate={() => undefined}
        followed={null}
        sparkSpan={60}
        live={false}
      />,
    );
    const marks = screen.getAllByText("unmapped");
    expect(marks).toHaveLength(1);
    expect(marks[0]?.getAttribute("href")).toBe("#/admin/bidders?code=zzcode");
  });
});
