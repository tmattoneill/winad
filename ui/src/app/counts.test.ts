import { describe, expect, it } from "vitest";
import { auctionsTitle } from "./counts";

describe("auctionsTitle", () => {
  it("splits hook and inferred auctions when a session has both", () => {
    expect(auctionsTitle({ total: 12, hook: 10, inferred: 2 })).toBe("12 auctions (10 hook, 2 inferred)");
  });

  it("says when every auction is inferred from traffic", () => {
    expect(auctionsTitle({ total: 1450, hook: 0, inferred: 1450 })).toBe(
      "1,450 auctions, inferred from traffic (no Prebid hooks)",
    );
  });

  it("names the hooks when there is nothing inferred", () => {
    expect(auctionsTitle({ total: 1, hook: 1, inferred: 0 })).toBe("1 auction (Prebid hooks)");
  });
});
