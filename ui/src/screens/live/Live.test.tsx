import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useScope } from "../../app/store";
import Live from "./Live";

const initial = useScope.getState();

class FakeEventSource {
  static instances: FakeEventSource[] = [];
  static readonly CLOSED = 2;
  readyState = 1;
  url: string;
  listeners: Record<string, ((e: MessageEvent<string>) => void)[]> = {};
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  closed = false;

  constructor(url: string) {
    this.url = url;
    FakeEventSource.instances.push(this);
  }

  addEventListener(name: string, fn: (e: MessageEvent<string>) => void) {
    (this.listeners[name] ??= []).push(fn);
  }

  close() {
    this.closed = true;
  }

  send(name: string, data: unknown) {
    for (const fn of this.listeners[name] ?? []) fn({ data: JSON.stringify(data) } as MessageEvent<string>);
  }
}

const row = (bidder: string, state: string, bids: number) => ({
  bidder, category: "ssp", path: "client", req: 10, net_req: 10, slots: 20, open: 1, bids, no_bids: 0,
  bid_rate: (bids / 20) * 100, won: 0, timeouts: 0, errors: 0, median_ms: 200, p95_ms: 300,
  latency_source: "network", last_cpm: bids ? 1.84 : null, max_cpm: bids ? 4.1 : null, currency: "USD",
  obs: [], obs_value: null, obs_currency: null, rendered: 0, bought: 0, spark: new Array(60).fill(bids ? 1 : 0),
  state, last_row: 42, last_t: 1,
});

const meters = {
  duration_s: 462, auctions: 38, auctions_per_min: 4.9, refresh_gap_median_s: 31, bids: 412, slots: 2976,
  requests: 2976, bid_rate: 13.8, in_flight: 12, in_flight_source: "network", timeouts: 57, timeout_rate: 1.9,
  top_timeout: { bidder: "OneTag", timeouts: 41 }, observed: [{ currency: "USD", value: 0.094, per_hour: 0.73 }],
  rendered_wins: 31, gam_renders: 30, running_auction: null, spark_span_s: 60, hooks: true,
};

beforeEach(() => {
  useScope.setState({ ...initial, session: 14, screen: "live" }, true);
  FakeEventSource.instances = [];
  vi.stubGlobal("EventSource", FakeEventSource);
  vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ state: "idle", running: false, session_id: null, items: [] }), { status: 200 })));
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <Live />
    </QueryClientProvider>,
  );
}

describe("Live", () => {
  it("renders the stream: meters, bidders, tail, keys, and the final state", () => {
    mount();
    const es = FakeEventSource.instances[0]!;
    expect(es.url).toContain("/api/live/stream?session=14");
    act(() => {
      es.send("hello", {
        source: "bus", live: true, interval: 1, query: { q: "", terms: [], errors: [] },
        session: { id: 14, label: "x", profile: "medal", started_at: 1000, ended_at: null, end_reason: null, live: true },
      });
      es.send("snapshot", {
        session_id: 14, live: true, final: false, now: 1462, meters,
        rows: [row("PubMatic", "healthy", 96), row("OpenX", "silent", 0)],
        events: [{ kind: "ad_event", t: 1460, row: null, run_id: 1, library: "prebid", type: "bidResponse", auction_id: "A", ad_unit: "sidebar_300x250", bidder: "pubmatic", vendor: "PubMatic", cpm: 1.84, currency: "USD", size: "300x250", media_type: "banner", source: "client", ttr: 212, status: null, ad_id: null, slots: null, timeout: null, backfill: false }],
      });
    });
    expect(screen.getByText("PubMatic")).toBeTruthy();
    expect(screen.getByText("OpenX")).toBeTruthy();
    expect(screen.getByText("13.8%")).toBeTruthy();
    expect(screen.getByText(/57 timeouts, 41 from OneTag/)).toBeTruthy();
    expect(screen.getByText(/REC 00:07:42/)).toBeTruthy();
    expect(screen.getByText("BID")).toBeTruthy();

    // Space pauses the tail; new lines queue.
    fireEvent.keyDown(window, { key: " " });
    act(() => {
      es.send("console", { kind: "console", t: 1461, row: 3, run_id: 1, level: "error", source: "network", text: "CORS blocked", url: "https://api.rlcdn.com/x" });
    });
    expect(screen.getByText(/paused, 1 queued/)).toBeTruthy();
    expect(screen.queryByText("CORS blocked")).toBeNull();
    fireEvent.keyDown(window, { key: " " });
    expect(screen.getByText("CORS blocked")).toBeTruthy();

    // s changes the sort; Tab switches mode.
    fireEvent.keyDown(window, { key: "s" });
    expect(screen.getByText(/sorted by bidder, ascending/)).toBeTruthy();
    fireEvent.keyDown(window, { key: "Tab" });
    expect(screen.getByText(/comes with the Auctions screen/)).toBeTruthy();
    fireEvent.keyDown(window, { key: "Tab" });
    expect(screen.getByRole("log")).toBeTruthy();

    act(() => {
      es.send("snapshot", { session_id: 14, live: false, final: true, now: 1500, meters, rows: [row("PubMatic", "healthy", 96)], events: [] });
      es.send("end", { session_id: 14, reason: "stopped by user" });
    });
    expect(es.closed).toBe(true);
    expect(screen.getByText(/Session #14 ended: stopped by user/)).toBeTruthy();
    expect(screen.getByText("■ ENDED")).toBeTruthy();
  });

  it("marks empty slots, dropped hook events and cut payloads in the tail", () => {
    mount();
    const es = FakeEventSource.instances[0]!;
    const hook = { kind: "ad_event", t: 1460, row: null, run_id: 1, auction_id: null, ad_unit: null, bidder: null, vendor: null, cpm: null, currency: null, size: null, media_type: null, source: null, ttr: null, ad_id: null, slots: null, timeout: null, backfill: false };
    act(() => {
      es.send("hello", {
        source: "bus", live: true, interval: 1, query: { q: "", terms: [], errors: [] },
        session: { id: 14, label: "x", profile: "medal", started_at: 1000, ended_at: null, end_reason: null, live: true },
      });
      es.send("snapshot", {
        session_id: 14, live: true, final: false, now: 1462, meters, rows: [],
        events: [
          { ...hook, library: "gpt", type: "slotRenderEnded", status: "empty", ad_unit: "sidebar_300x250" },
          { ...hook, library: "winad", type: "hookDropped", status: null, dropped: { reason: "oversized", bytes: 5_452_595, lib: "prebid", type: "auctionEnd" } },
          { ...hook, library: "prebid", type: "auctionEnd", status: null, truncated: { original_bytes: 131072, limit_bytes: 65536, fields: ["data.targeting"] } },
        ],
      });
    });
    expect(screen.getByText("EMPTY")).toBeTruthy();
    expect(screen.queryByText("RND")).toBeNull();
    expect(screen.getByText("HOOK")).toBeTruthy();
    expect(screen.getByText("hook event dropped: oversized, 5.2 MB (prebid auctionEnd)")).toBeTruthy();
    expect(screen.getByText("▲ cut")).toBeTruthy();
    expect(screen.getByTitle("payload cut to fit: 128.0 KB to 64.0 KB (data.targeting)")).toBeTruthy();
    // The dropped event stays in the tail when only errors are shown: the capture lost data.
    fireEvent.keyDown(window, { key: "e" });
    expect(screen.getByText("HOOK")).toBeTruthy();
    expect(screen.queryByText("EMPTY")).toBeNull();
  });

  it("stops with a message when the server refuses the stream, and Retry opens it again", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ error: "not_found", message: "no session 14" }), { status: 404 })));
    mount();
    const es = FakeEventSource.instances[0]!;
    act(() => es.onerror?.());
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("The live stream stopped.");
    expect(alert.textContent).toContain("no session 14");
    expect(screen.getByText("● STREAM STOPPED")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(FakeEventSource.instances).toHaveLength(2);
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("offers to follow a live session that is writing, not a stale one", async () => {
    const now = Date.now() / 1000;
    const listed = (id: number, over: object) => ({ id, live: true, ended_at: null, started_at: now - 3600, minutes: 60, label: null, profile: "medal", ...over });
    const sessions = [listed(19, { minutes: 20 }), listed(16, {})]; // 19 stopped writing 40 minutes ago; 16 wrote just now
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => new Response(JSON.stringify(url.endsWith("/api/sessions") ? { items: sessions } : { items: [] }), { status: 200 })),
    );
    mount();
    const es = FakeEventSource.instances[0]!;
    act(() => {
      es.send("hello", {
        source: "store", live: false, interval: 1, query: { q: "", terms: [], errors: [] },
        session: { id: 14, label: "x", profile: "medal", started_at: 1000, ended_at: 1100, end_reason: "stopped by user", live: false },
      });
      es.send("end", { session_id: 14, reason: "stopped by user" });
    });
    expect(await screen.findByRole("button", { name: "Follow live session #16" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: /#19/ })).toBeNull();
  });
});
