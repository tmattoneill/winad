import { describe, expect, it } from "vitest";
import type { Creative } from "../../api/creatives";
import { advertiserText, bidderLine, compileCreativeFilter, creativeAsNote, isInlineImage, joinLabel, placeholder, priceText, sections } from "./creativesView";

function creative(over: Partial<Creative> = {}): Creative {
  return {
    id: "a".repeat(64),
    kind: "image",
    sha256: "a".repeat(64),
    mime_type: "image/jpeg",
    width: 300,
    height: 250,
    size: "300x250",
    bytes: 48_000,
    served: 11,
    first_seen: 1,
    hosts: ["s0.2mdn.net"],
    vendor: "Google video media",
    bidder: "pubmatic",
    bid_vendor: "Prebid Server",
    bidder_vendor: "PubMatic",
    buyers: ["Google DV360"],
    adomain: ["ticketmaster.com"],
    advertiser: "ticketmaster.com",
    price: 1.84,
    currency: "USD",
    price_source: "hook",
    crid: "5873",
    won: 11,
    join: "markup",
    markup_id: null,
    markup_ids: [],
    request_rows: [3],
    example_url: null,
    icon: false,
    group: null,
    ...over,
  };
}

describe("creatives display logic", () => {
  it("shows raster and SVG images from the blob store, never markup", () => {
    expect(isInlineImage(creative())).toBe(true);
    expect(isInlineImage(creative({ mime_type: "image/svg+xml" }))).toBe(true);
    expect(isInlineImage(creative({ mime_type: "IMAGE/SVG+XML" }))).toBe(true);
    expect(isInlineImage(creative({ mime_type: "image/x-icon" }))).toBe(false);
    expect(isInlineImage(creative({ mime_type: null }))).toBe(false);
    expect(isInlineImage(creative({ kind: "html", mime_type: "text/html" }))).toBe(false);
    expect(isInlineImage(creative({ kind: "html", mime_type: "image/svg+xml" }))).toBe(false);
    expect(placeholder(creative({ kind: "html", mime_type: "text/html" }))).toEqual(["[HTML]", "300x250"]);
    expect(placeholder(creative({ mime_type: "image/svg+xml", size: null }))).toEqual(["[SVG]", "size unknown"]);
  });

  it("writes bidder lines and prices", () => {
    expect(bidderLine(creative())).toBe("PubMatic via Prebid Server");
    expect(bidderLine(creative({ bid_vendor: "PubMatic" }))).toBe("PubMatic");
    expect(bidderLine(creative({ bidder: null, bidder_vendor: null, bid_vendor: null }))).toBe("Google video media (host, no bid joined)");
    expect(priceText(creative())).toBe("$1.84");
    expect(priceText(creative({ price: 0.06999999999999999 }))).toBe("$0.070");
    expect(priceText(creative({ price: null }))).toBe("–");
  });

  it("names a Google-filled ad's click destination without calling it an advertiser domain", () => {
    const g = creative({ filled: "google", destination: "shop.example", adomain: [], bidder: null, bidder_vendor: null, price: null, won: 0, join: "gam" });
    expect(bidderLine(g)).toBe("Google-filled (no Prebid bid)");
    expect(advertiserText(g)).toBe("shop.example (click destination, not declared)");
    expect(advertiserText(creative({ adomain: [] }))).toBe("unknown");
    expect(joinLabel("frame", "google")).toContain("Google-filled");
    expect(joinLabel("nested", "google")).toContain("Google-filled");
    expect(joinLabel("nested")).toContain("the bid's frame");
    expect(joinLabel(null, "google")).toContain("wasn't saved");
    expect([creative(), g].filter(compileCreativeFilter("is:google").test)).toEqual([g]);
    expect([creative(), g].filter(compileCreativeFilter("shop.example").test)).toEqual([g]);
  });

  it("filters with the creatives subset of the query language", () => {
    const items = [
      creative(),
      creative({ id: "b", adomain: ["chase.com"], size: "728x90", buyers: [], kind: "vast", price: null, won: 0 }),
    ];
    const ids = (q: string) => items.filter(compileCreativeFilter(q).test).map((c) => c.id[0]);
    expect(ids("")).toEqual(["a", "b"]);
    expect(ids("adomain:ticketmaster.com")).toEqual(["a"]);
    expect(ids("size:728x90")).toEqual(["b"]);
    expect(ids("buyer:dv360")).toEqual(["a"]);
    expect(ids('buyer:"Google DV360"')).toEqual(["a"]);
    expect(ids("kind:image,vast")).toEqual(["a", "b"]);
    expect(ids("-adomain:chase")).toEqual(["a"]);
    expect(ids("is:unpriced")).toEqual(["b"]);
    expect(ids("is:won")).toEqual(["a"]);
    expect(ids("chase")).toEqual(["b"]);
    const bad = compileCreativeFilter("nope:1 kind:gif cpm>1");
    expect(bad.errors.map((e) => e.term)).toEqual(["nope:1", "kind:gif"]);
    expect(compileCreativeFilter("").active).toBe(false);
  });

  it("lays out sections in server order", () => {
    const s = sections([
      creative({ id: "1", group: "x" }),
      creative({ id: "2", group: "x" }),
      creative({ id: "3", group: "y" }),
    ]);
    expect(s.map((g) => [g.key, g.items.length])).toEqual([
      ["x", 2],
      ["y", 1],
    ]);
    expect(sections([creative()])[0]!.key).toBeNull();
  });

  it("copies a creative as a note", () => {
    const note = creativeAsNote(creative(), 3);
    expect(note.split("\n")[0]).toBe("Creative image 300x250 served 11x (WinAd session 3)");
    expect(note).toContain("Prebid CPM: $1.84");
    const fromResponse = creativeAsNote(creative({ price_source: "bid response" }), 7);
    expect(fromResponse).toContain("bidder's bid: $1.84");
  });
});
