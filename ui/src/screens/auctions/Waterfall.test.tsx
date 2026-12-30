import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { useScope } from "../../app/store";
import { sampleAuction } from "./fixtures";
import Waterfall, { barClass, bidderJoinText } from "./Waterfall";
import type { Seat } from "../../api/auctions";
import type { WaterfallRow } from "./geometry";

const initial = useScope.getState();

describe("Waterfall", () => {
  beforeEach(() => useScope.setState(initial, true));
  afterEach(() => cleanup());

  it("draws the timeout line and bars at their offsets", () => {
    render(<Waterfall auction={sampleAuction()} />);
    const width = 420; // no ResizeObserver in jsdom: the fallback width
    const line = screen.getByTestId("timeout-line");
    expect(Number(line.getAttribute("x1"))).toBeCloseTo((1500 / 1810) * width, 3);
    const bar = screen.getByTestId("bar-b:pubmatic");
    expect(Number(bar.getAttribute("x"))).toBeCloseTo((10 / 1810) * width, 3);
    expect(Number(bar.getAttribute("width"))).toBeCloseTo((202 / 1810) * width, 3);
    expect(screen.getByTestId("late-b:onetag")).toBeTruthy();
    expect(screen.getByText(/1,500 timeout/)).toBeTruthy();
  });

  it("labels outcomes in words, not colour alone", () => {
    render(<Waterfall auction={sampleAuction()} />);
    expect(screen.getByText(/WON/)).toBeTruthy();
    expect(screen.getByText(/late bid \(Prebid CPM \$2\.10\) at 1,720 ms/)).toBeTruthy();
    expect(screen.getByText(/2 seats called, 1 bid/)).toBeTruthy();
    expect(screen.getByText(/rendered 300x250, viewable at \+4,000 ms/)).toBeTruthy();
    expect(screen.getByText(/joined by hb_adid/)).toBeTruthy();
  });

  it("names every price, and says why the Prebid CPM differs from the bidder's bid", () => {
    render(<Waterfall auction={sampleAuction()} />);
    // Hook bids are Prebid CPMs; the adjusted one (drawn as its Prebid Server seat) says so.
    expect(screen.getAllByText("Prebid CPM").length).toBeGreaterThan(2);
    const steps = screen.getAllByTestId("price-step");
    expect(steps.map((s) => s.textContent?.trim())).toEqual(["−5.3% in Prebid"]);
    expect(steps[0]?.getAttribute("title")).toBe(
      "Prebid Server's bid $0.950 → Prebid CPM $0.900 (−5.3% in Prebid) → paid: not visible to YieldScope",
    );
    // GAM gets the price bucket, named as such, never a bare hb_pb.
    expect(screen.getByText("GAM price bucket 1.80")).toBeTruthy();
  });

  it("says how each bidder's request was joined", () => {
    render(<Waterfall auction={sampleAuction()} />);
    expect(screen.getByText(/joined by auction id/)).toBeTruthy(); // pubmatic
    expect(screen.getByText(/joined by vendor \+ time/)).toBeTruthy(); // rubicon
    expect(bidderJoinText("bid_id")).toBe("joined by bid id");
    expect(bidderJoinText("transaction_id")).toBe("joined by ad unit transaction id");
    expect(bidderJoinText("inferred")).toBe("");
    expect(bidderJoinText(null)).toBe("");
  });

  it("opens a bar's request in the drawer", () => {
    render(<Waterfall auction={sampleAuction()} />);
    fireEvent.click(screen.getByRole("button", { name: "pubmatic" }));
    expect(useScope.getState().drawer.row).toBe(21);
    fireEvent.click(screen.getByTestId("bar-b:rubicon"));
    expect(useScope.getState().drawer.row).toBe(22);
    fireEvent.click(screen.getByRole("button", { name: "Google Ad Manager" }));
    expect(useScope.getState().drawer.row).toBe(40);
  });
});

describe("barClass", () => {
  it("marks Prebid Server seats placed by time, not ones named in the response", () => {
    const seat: Seat = {
      seat: "ix_s2s", vendor: "Index Exchange", ms: 900, start_ms: 10, end_ms: 910, outcome: "no_bid",
      bids: [], hook_bid: null, hook_bidder: "ix_s2s", errors: [], source: "hook",
    };
    const row = (join: Seat["join"]): WaterfallRow => ({
      key: "s", kind: "seat", label: "ix_s2s", path: "seat", start: 10, end: 910,
      outcome: "no_bid", row: 1, marker: null, seat: { ...seat, join },
    });
    expect(barClass(row("time"))).toBe("wf-nobid wf-placed");
    expect(barClass(row("seat"))).toBe("wf-nobid");
    expect(barClass(row(null))).toBe("wf-nobid");
  });
});
