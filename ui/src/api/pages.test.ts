import type { InfiniteData } from "@tanstack/react-query";
import { describe, expect, it } from "vitest";
import { LIVE_AUCTIONS_POLL_MS, LIVE_POLL_MAX_PAGES, LIVE_POLL_MS, dedupePages, liveListInterval } from "./pages";

interface Page {
  items?: { id: number | string; n?: number }[];
  total: number;
  next_cursor: string | null;
}

function pages(...items: (Page["items"])[]): InfiniteData<Page, string | null> {
  return {
    pages: items.map((list, i) => ({ items: list, total: 100, next_cursor: `${i + 1}` })),
    pageParams: items.map((_, i) => (i === 0 ? null : `${i}`)),
  };
}

describe("dedupePages", () => {
  it("drops a row that page 2 repeats because new rows pushed it down", () => {
    // Page 1 was fetched, three newer rows arrived, then page 2 started three rows early.
    const data = pages([{ id: 5 }, { id: 4 }, { id: 3 }], [{ id: 3 }, { id: 2 }, { id: 1 }]);
    const out = dedupePages(data);
    expect(out.pages.map((p) => p.items?.map((r) => r.id))).toEqual([[5, 4, 3], [2, 1]]);
    const flat = out.pages.flatMap((p) => p.items ?? []);
    expect(new Set(flat.map((r) => r.id)).size).toBe(flat.length);
  });

  it("keeps the first copy, in order, and the rest of each page", () => {
    const out = dedupePages(pages([{ id: "a", n: 1 }, { id: "b" }], [{ id: "a", n: 2 }, { id: "c" }]));
    expect(out.pages[0]?.items).toEqual([{ id: "a", n: 1 }, { id: "b" }]);
    expect(out.pages[1]?.items).toEqual([{ id: "c" }]);
    expect(out.pages[1]?.total).toBe(100);
    expect(out.pages[1]?.next_cursor).toBe("2");
    expect(out.pageParams).toEqual([null, "1"]);
  });

  it("leaves data without repeats untouched, as the same object", () => {
    const data = pages([{ id: 1 }, { id: 2 }], [{ id: 3 }]);
    expect(dedupePages(data)).toBe(data);
  });

  it("copes with pages that carry no items (the console's grouped response)", () => {
    const data = pages(undefined, [{ id: 1 }], [{ id: 1 }]);
    const out = dedupePages(data);
    expect(out.pages[0]?.items).toBeUndefined();
    expect(out.pages[1]?.items).toEqual([{ id: 1 }]);
    expect(out.pages[2]?.items).toEqual([]);
  });

  it("does not mix a number id with the same text id", () => {
    const out = dedupePages(pages([{ id: 1 }], [{ id: "1" }]));
    expect(out.pages.flatMap((p) => p.items ?? [])).toHaveLength(2);
  });
});

describe("liveListInterval", () => {
  it("polls a live session's lists", () => {
    expect(liveListInterval(true, 1)).toBe(LIVE_POLL_MS);
    expect(liveListInterval(true, LIVE_POLL_MAX_PAGES)).toBe(LIVE_POLL_MS);
  });

  it("takes a slower rate when the caller asks for one", () => {
    expect(liveListInterval(true, 1, LIVE_AUCTIONS_POLL_MS)).toBe(LIVE_AUCTIONS_POLL_MS);
    expect(LIVE_AUCTIONS_POLL_MS).toBeGreaterThan(LIVE_POLL_MS);
  });

  it("does not poll an ended session", () => {
    expect(liveListInterval(false, 1)).toBe(false);
  });

  it("stops refetching once many pages are loaded, so one poll stays cheap", () => {
    expect(liveListInterval(true, LIVE_POLL_MAX_PAGES + 1)).toBe(false);
  });
});
