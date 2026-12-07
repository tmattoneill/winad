import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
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
    join: "markup", markup_id: HTML_ID, markup_ids: [HTML_ID], request_rows: [7, 8], example_url: null, icon: false,
    group: "ticketmaster.com", ...over,
  };
}

const list: CreativesResponse = {
  session_id: 3, group: "advertiser", total: 2,
  items: [creative({}), creative({ id: HTML_ID, sha256: HTML_ID, kind: "html", mime_type: "text/html", markup_id: null, request_rows: [5] })],
  groups: [{ key: "ticketmaster.com", count: 2, served: 4, unknown: false }],
  counts: { image: 1, video: 0, html: 1, vast: 0, icons_hidden: 3 }, unpriced: 0, video_media: [],
};
const detail: CreativeDetail = {
  session_id: 3, item: list.items[0]!, requests: [{ id: 7, method: "GET", url: "https://s0.2mdn.net/simgad/1", host: "s0.2mdn.net", status: 200, wall_time: 1, resource_type: "Image", vendor: null }],
  markup: { id: HTML_ID, kind: "html", source: "adm", text: MARKUP, length: MARKUP.length, clipped: false }, bids: [], images: [],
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
      const body = empty ? { ...list, total: 0, items: [], groups: [], counts: { image: 0, video: 0, html: 0, vast: 0, icons_hidden: 0 } } : (override ?? list);
      return new Response(JSON.stringify(body), { status: 200 });
    }),
  );
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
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
    await screen.findAllByText("[HTML]", { selector: ".cre-ph span" }); // the preview (detail.images is empty)
    expect(useScope.getState().feedback.text).toBe("1 creative");
    expect(useScope.getState().feedback.errors.map((e) => e.term)).toEqual(["nope:1"]);
  });

  it("shows SVG creatives as an <img> from the blob store, never as markup", async () => {
    const svg = creative({ mime_type: "image/svg+xml", width: 15, height: 15, size: "15x15" });
    override = { ...list, total: 1, items: [svg], counts: { image: 1, video: 0, html: 0, vast: 0, icons_hidden: 0 } };
    const { container } = mount();
    await screen.findAllByAltText(/image\/svg\+xml creative/);
    const srcs = Array.from(container.querySelectorAll("img")).map((i) => i.getAttribute("src"));
    expect(srcs.length).toBeGreaterThan(0);
    expect(srcs.every((s) => s === `/api/blobs/${SHA}`)).toBe(true);
    expect(screen.queryByText("[SVG]")).toBeNull();
    expect(container.querySelector("iframe, object, embed")).toBeNull();
  });

  it("opens on served creatives; Won in Prebid narrows and All shows losing bids", async () => {
    const lostId = "ef".repeat(32);
    const lost = creative({ id: lostId, sha256: lostId, kind: "html", mime_type: "text/html", markup_id: null, won: 0, advertiser: "lost.example" });
    const google = creative({ id: "0f".repeat(32), kind: "html", mime_type: "text/html", filled: "google", join: "gam", markup_id: null, markup_ids: [], won: 0, advertiser: "google-filled.example" });
    override = { ...list, total: 4, items: [...list.items, lost, google], counts: { image: 1, video: 0, html: 3, vast: 0, icons_hidden: 0 } };
    mount();
    const chip = await screen.findByRole("button", { name: /^Served/ });
    expect(chip.getAttribute("aria-pressed")).toBe("true");
    expect(await screen.findByText("google-filled.example")).toBeTruthy();
    expect(screen.queryByText("lost.example")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /^Won in Prebid/ }));
    await waitFor(() => expect(useScope.getState().feedback.text).toBe("2 creatives"));
    expect(screen.queryByText("google-filled.example")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /^All/ }));
    expect(await screen.findByText("lost.example")).toBeTruthy();
    expect(useScope.getState().feedback.text).toBe("4 creatives");
  });

  it("shows the image a markup's bid drew on its card, from the blob store", async () => {
    override = { ...list, items: [list.items[1]!, list.items[0]!] }; // the HTML card first
    const { container } = mount();
    const alts = await screen.findAllByAltText(/creative drawn by this html/);
    expect(alts.length).toBeGreaterThan(0);
    expect(alts.every((i) => i.getAttribute("src") === `/api/blobs/${SHA}`)).toBe(true);
    expect(container.querySelector("script, iframe")).toBeNull();
  });

  it("plays an ad video only after Play is clicked", async () => {
    const url = "https://gcdn.2mdn.net/videoplayback/id/abc/file/file.mp4";
    const video = { url, host: "gcdn.2mdn.net", type: "video/mp4", vendor: "Google video media", ad_system: "DCM", title: "Spot", advertiser: null, duration: "00:00:15", first_seen: 1, bytes: 900 };
    const id = "1a".repeat(32);
    const vastId = "2b".repeat(32);
    const card = creative({ id, sha256: id, kind: "video", mime_type: "video/mp4", video, join: "vast", markup_id: null, markup_ids: [vastId], advertiser: "brand.example", adomain: ["brand.example"], request_rows: [9] });
    const vast = creative({ id: vastId, sha256: vastId, kind: "vast", mime_type: "text/xml", has_video: true, markup_id: null, markup_ids: [] });
    override = { ...list, total: 2, items: [card, vast] };
    const { container } = mount();
    const play = await screen.findByRole("button", { name: /^▶ Play/ });
    expect(useScope.getState().feedback.text).toBe("1 creative"); // the VAST is folded into its video
    expect(container.querySelector("video, iframe, source")).toBeNull();
    fireEvent.click(play);
    expect(container.querySelector("video")?.getAttribute("src")).toBe(url);
    expect(screen.getByRole("link", { name: /new tab/ }).getAttribute("rel")).toBe("noopener noreferrer");
    fireEvent.error(container.querySelector("video")!);
    expect(screen.getByText(/can't play here/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /^Won in Prebid/ }));
    await waitFor(() => expect(useScope.getState().feedback.text).toBe("2 creatives"));
  });

  it.each([["javascript:alert(1)", 0], ["http://cdn.example/a.mp4", 1]])("never plays %s", async (url, links) => {
    const id = "1a".repeat(32);
    const video = { url, host: null, type: "video/mp4", vendor: null, ad_system: null, title: "Spot", advertiser: null, duration: null, first_seen: 1, bytes: 900 };
    override = { ...list, total: 1, items: [creative({ id, sha256: id, kind: "video", video, markup_id: null, markup_ids: [] })] };
    mount();
    expect((await screen.findAllByText(/Spot/)).length).toBeGreaterThan(0);
    expect(screen.queryByRole("button", { name: /^▶ Play/ })).toBeNull();
    expect(screen.queryAllByRole("link", { name: /new tab/ }).length).toBe(links);
  });

  it("offers every creative when no win was matched", async () => {
    override = { ...list, items: list.items.map((c) => ({ ...c, won: 0 })) };
    mount();
    fireEvent.click(await screen.findByRole("button", { name: /^Won in Prebid/ }));
    fireEvent.click(await screen.findByRole("button", { name: /Show all 2 creatives/ }));
    await waitFor(() => expect(useScope.getState().feedback.text).toBe("2 creatives"));
  });

  it("moves Up and Down by the rows the browser laid out, across group headers", async () => {
    const ids = ["10", "20", "30", "40", "50"].map((n) => n.repeat(32));
    const cards = ids.map((id, n) =>
      creative({ id, sha256: id, group: n < 3 ? "a.example" : "b.example", advertiser: `adv${n}`, markup_id: null, markup_ids: [], request_rows: [n] }),
    );
    override = { ...list, total: 5, items: cards, counts: { image: 5, video: 0, html: 0, vast: 0, icons_hidden: 0 } };
    // Three columns under the first header; the second group starts a new row, further down.
    const box = (left: number, top: number, width: number) => ({ left, top, width, height: 200, right: left + width, bottom: top + 200, x: left, y: top, toJSON: () => ({}) }) as DOMRect;
    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
      const n = ids.indexOf(this.dataset.id ?? "");
      if (n < 0) return box(0, 0, 0);
      return n < 3 ? box(n * 110, 40, 100) : box((n - 3) * 110, 300, 100);
    });
    mount();
    const grid = await screen.findByLabelText("Creatives gallery");
    const selectedId = () => grid.querySelector(".cre-card.selected")?.getAttribute("data-id");
    expect(selectedId()).toBe(ids[0]);
    fireEvent.keyDown(grid, { key: "ArrowDown" });
    expect(selectedId()).toBe(ids[3]); // a guessed column count of two would have chosen the third card
    fireEvent.keyDown(grid, { key: "ArrowDown" });
    expect(selectedId()).toBe(ids[3]); // last row
    fireEvent.keyDown(grid, { key: "ArrowRight" });
    expect(selectedId()).toBe(ids[4]);
    fireEvent.keyDown(grid, { key: "k" });
    expect(selectedId()).toBe(ids[1]);
    fireEvent.keyDown(grid, { key: "ArrowUp" });
    expect(selectedId()).toBe(ids[1]); // first row
  });

  it("has an empty state", async () => {
    empty = true;
    mount();
    expect(await screen.findByText("No stored creatives in this session")).toBeTruthy();
  });
});
