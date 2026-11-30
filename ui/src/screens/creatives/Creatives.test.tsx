import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Creative, CreativeDetail, CreativesResponse } from "../../api/creatives";
import { useScope } from "../../app/store";
import Creatives from "./Creatives";

const initial = useScope.getState();
const SHA = "ab".repeat(32);
const HTML_ID = "cd".repeat(32);
const MARKUP = '<div><img src="https://s0.2mdn.net/simgad/1"><script>alert(1)</script></div>';

function creative(over: Partial<Creative>): Creative {
  return {
    id: SHA, kind: "image", sha256: SHA, mime_type: "image/png", width: 300, height: 250, size: "300x250",
    bytes: 1000, served: 2, first_seen: 1, hosts: ["s0.2mdn.net"], vendor: null, bidder: "pubmatic",
    bid_vendor: "Prebid Server", bidder_vendor: "PubMatic", buyers: [], adomain: ["ticketmaster.com"],
    advertiser: "ticketmaster.com", price: 1.4, currency: "USD", price_source: "hook", crid: "c-1", won: 1,
    join: "markup", markup_id: HTML_ID, request_rows: [7, 8], example_url: null, icon: false,
    group: "ticketmaster.com", ...over,
  };
}

const list: CreativesResponse = {
  session_id: 3, group: "advertiser", total: 2,
  items: [creative({}), creative({ id: HTML_ID, sha256: HTML_ID, kind: "html", mime_type: "text/html", markup_id: null, request_rows: [5] })],
  groups: [{ key: "ticketmaster.com", count: 2, served: 4, unknown: false }],
  counts: { image: 1, html: 1, vast: 0, icons_hidden: 3 }, unpriced: 0, video_media: [],
};
const detail: CreativeDetail = {
  session_id: 3, item: list.items[0]!, requests: [{ id: 7, method: "GET", url: "https://s0.2mdn.net/simgad/1", host: "s0.2mdn.net", status: 200, wall_time: 1, resource_type: "Image", vendor: null }],
  markup: { id: HTML_ID, kind: "html", text: MARKUP, length: MARKUP.length, clipped: false }, bids: [], images: [],
};
let empty = false;
let override: CreativesResponse | null = null;

beforeEach(() => {
  empty = false;
  override = null;
  useScope.setState({ ...initial, session: 3, screen: "creatives" }, true);
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      if (url.startsWith("/api/creatives/")) return new Response(JSON.stringify(detail), { status: 200 });
      const body = empty ? { ...list, total: 0, items: [], groups: [], counts: { image: 0, html: 0, vast: 0, icons_hidden: 0 } } : (override ?? list);
      return new Response(JSON.stringify(body), { status: 200 });
    }),
  );
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <Creatives />
    </QueryClientProvider>,
  );
}

describe("Creatives screen", () => {
  it("loads images only from the local blob store and shows markup as text", async () => {
    const { container } = mount();
    expect(await screen.findByText(/Bid markup, shown as text/)).toBeTruthy();
    const srcs = Array.from(container.querySelectorAll("img")).map((i) => i.getAttribute("src"));
    expect(srcs.length).toBeGreaterThan(0);
    expect(srcs.every((s) => s === `/api/blobs/${SHA}`)).toBe(true);
    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("pre")?.textContent).toContain("<script>alert(1)</script>");
    expect(useScope.getState().feedback.text).toBe("2 creatives");
  });

  it("opens the source request in the drawer", async () => {
    mount();
    fireEvent.click(await screen.findByRole("button", { name: /Open source request/ }));
    expect(useScope.getState().drawer.row).toBe(7);
  });

  it("filters with the query bar and reports bad terms", async () => {
    useScope.setState({ q: "kind:html nope:1" });
    mount();
    await screen.findAllByText("[HTML]", { selector: ".cre-ph span" }); // card and preview
    expect(useScope.getState().feedback.text).toBe("1 creative");
    expect(useScope.getState().feedback.errors.map((e) => e.term)).toEqual(["nope:1"]);
  });

  it("shows SVG creatives as an <img> from the blob store, never as markup", async () => {
    const svg = creative({ mime_type: "image/svg+xml", width: 15, height: 15, size: "15x15" });
    override = { ...list, total: 1, items: [svg], counts: { image: 1, html: 0, vast: 0, icons_hidden: 0 } };
    const { container } = mount();
    await screen.findAllByAltText(/image\/svg\+xml creative/);
    const srcs = Array.from(container.querySelectorAll("img")).map((i) => i.getAttribute("src"));
    expect(srcs.length).toBeGreaterThan(0);
    expect(srcs.every((s) => s === `/api/blobs/${SHA}`)).toBe(true);
    expect(screen.queryByText("[SVG]")).toBeNull();
    expect(container.querySelector("iframe, object, embed")).toBeNull();
  });

  it("has an empty state", async () => {
    empty = true;
    mount();
    expect(await screen.findByText("No stored creatives in this session")).toBeTruthy();
  });
});
