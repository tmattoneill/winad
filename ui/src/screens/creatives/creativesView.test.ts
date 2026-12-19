import { describe, expect, it } from "vitest";
import type { Creative } from "../../api/creatives";
import {
  advertiserText,
  bidderLine,
  compileCreativeFilter,
  creativeAsNote,
  isInlineImage,
  joinLabel,
  placeholder,
  priceText,
  rowNeighbour,
  sections,
  type CardBox,
} from "./creativesView";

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

  describe("moving between rows of the gallery", () => {
    // Two groups: three cards under the first header, two under the second. Where the browser
    // puts a card is all we know, so the cards come as measured boxes.
    const card = (id: string, left: number, top: number, width = 100): CardBox => ({ id, left, top, width });
    const boxes = [card("a", 0, 40), card("b", 110, 40), card("c", 220, 40), card("d", 0, 300), card("e", 110, 300)];

    it("goes to the card below, nearest in the column", () => {
      expect(rowNeighbour(boxes, "a", 1)).toBe("d");
      expect(rowNeighbour(boxes, "b", 1)).toBe("e");
      expect(rowNeighbour(boxes, "c", 1)).toBe("e"); // nothing under c: the nearest one in the next row
    });

    it("goes to the card above, nearest in the column", () => {
      expect(rowNeighbour(boxes, "d", -1)).toBe("a");
      expect(rowNeighbour(boxes, "e", -1)).toBe("b");
    });

    it("stays put at the first and last row", () => {
      expect(rowNeighbour(boxes, "b", -1)).toBeNull();
      expect(rowNeighbour(boxes, "e", 1)).toBeNull();
    });

    it("treats a pixel of difference in top as the same row", () => {
      const uneven = [card("a", 0, 40), card("b", 110, 41), card("c", 0, 200.4), card("d", 110, 200)];
      expect(rowNeighbour(uneven, "b", 1)).toBe("d");
      expect(rowNeighbour(uneven, "c", -1)).toBe("a");
    });

    it("does nothing when the card is not laid out (width zero, or unknown id)", () => {
      expect(rowNeighbour([card("a", 0, 0, 0), card("b", 0, 0, 0)], "a", 1)).toBeNull();
      expect(rowNeighbour(boxes, "zzz", 1)).toBeNull();
    });
  });

  it("copies a creative as a note", () => {
    const note = creativeAsNote(creative(), 3);
    expect(note.split("\n")[0]).toBe("Creative image 300x250 served 11x (YieldScope session 3)");
    expect(note).toContain("Prebid CPM: $1.84");
    const fromResponse = creativeAsNote(creative({ price_source: "bid response" }), 7);
    expect(fromResponse).toContain("bidder's bid: $1.84");
  });
});
